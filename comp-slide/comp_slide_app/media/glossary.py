"""読み辞書（Glossary）: 固有語などの「用語と読み」の対応表。

- 保存先は `data_dir / "glossary.json"`（グローバル状態に依存しない設計）。
- 同じ `term` は 1 件（NFKC + casefold で同一判定）。空の読みは拒否。
- ファイルが壊れている場合は自動再生成せず `GlossaryCorrupt` で書き込みを拒否し、
  読み込み時は空リスト＋エラー理由（`GlossaryState.error`）を返す。
- `match_glossary` は純関数: NFKC 正規化・長語優先・英数境界チェック・重複区間非置換。
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger("comp_slide_app.media.glossary")

GLOSSARY_FILENAME = "glossary.json"
MAX_TERM_LEN = 100
MAX_READING_LEN = 200
MAX_NOTE_LEN = 200

_lock = threading.RLock()


class GlossaryError(Exception):
    """読み辞書操作の失敗（画面・ツールに出せる日本語の理由を持つ）。"""


class GlossaryInvalid(GlossaryError, ValueError):
    """入力が不正（空の語・空の読み・長すぎる等）。"""


class GlossaryExists(GlossaryError):
    """同じ term が既に登録されている。"""


class GlossaryNotFound(GlossaryError):
    """指定された term は登録されていない。"""


class GlossaryCorrupt(GlossaryError):
    """glossary.json が壊れていて書き込みを拒否した。"""


@dataclass(frozen=True)
class GlossaryEntry:
    term: str
    reading: str
    note: str = ""

    def to_dict(self) -> dict[str, str]:
        d = asdict(self)
        if not d["note"]:
            d.pop("note")
        return d


@dataclass(frozen=True)
class GlossaryState:
    entries: list[GlossaryEntry]
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class GlossaryMatch:
    start: int
    end: int
    term: str
    reading: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "term": self.term,
            "reading": self.reading,
        }


def glossary_path(data_dir: Path) -> Path:
    return Path(data_dir) / GLOSSARY_FILENAME


def term_key(term: str) -> str:
    """同じ語かどうかの鍵（全角半角・大小の違いを畳む）。"""
    return unicodedata.normalize("NFKC", str(term or "")).casefold().strip()


def validate_entry(term: Any, reading: Any, note: Any = "") -> GlossaryEntry:
    """入力を検証する。不正は `GlossaryInvalid`。前後の空白は落とす。"""
    if not isinstance(term, str) or not term.strip():
        raise GlossaryInvalid("用語（term）が空です")
    if not isinstance(reading, str) or not reading.strip():
        raise GlossaryInvalid("読み（reading）が空です。読みを指定してください")
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise GlossaryInvalid("メモ（note）は文字列で指定してください")
    t, r, n = term.strip(), reading.strip(), note.strip()
    if len(t) > MAX_TERM_LEN:
        raise GlossaryInvalid(f"用語は {MAX_TERM_LEN} 文字までです")
    if len(r) > MAX_READING_LEN:
        raise GlossaryInvalid(f"読みは {MAX_READING_LEN} 文字までです")
    if len(n) > MAX_NOTE_LEN:
        raise GlossaryInvalid(f"メモは {MAX_NOTE_LEN} 文字までです")
    for label, v in (("用語", t), ("読み", r)):
        if "\n" in v or "\r" in v:
            raise GlossaryInvalid(f"{label}に改行は含められません")
    return GlossaryEntry(term=t, reading=r, note=n)


def _read_file(path: Path) -> tuple[list[GlossaryEntry], list[str]]:
    if not path.is_file():
        return [], []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"ファイルを読めません: {exc}"]
    if isinstance(data, dict):
        data = data.get("entries")
    if not isinstance(data, list):
        return [], ["トップレベルが配列ではありません"]
    entries: list[GlossaryEntry] = []
    seen: set[str] = set()
    problems: list[str] = []
    for i, raw in enumerate(data):
        if not isinstance(raw, dict):
            problems.append(f"{i + 1} 件目が辞書ではありません")
            continue
        try:
            e = validate_entry(raw.get("term"), raw.get("reading"), raw.get("note", ""))
        except GlossaryInvalid as exc:
            problems.append(f"{i + 1} 件目（{raw.get('term')!r}）: {exc}")
            continue
        key = term_key(e.term)
        if key in seen:
            problems.append(f"{i + 1} 件目（{e.term!r}）が重複しています")
            continue
        seen.add(key)
        entries.append(e)
    return entries, problems


def load_glossary_state(data_dir: Path) -> GlossaryState:
    """読み辞書を読む（副作用なし）。壊れていれば空リストと理由を返す。"""
    path = glossary_path(data_dir)
    entries, problems = _read_file(path)
    if problems:
        tail = f" ほか {len(problems) - 5} 件" if len(problems) > 5 else ""
        reason = f"glossary.json が壊れています（{path}）: " + " / ".join(problems[:5]) + tail
        logger.warning("%s — Glossary is NOT applied and writes are refused until fixed", reason)
        return GlossaryState([], reason)
    return GlossaryState(entries, None)


def load_glossary(data_dir: Path) -> list[GlossaryEntry]:
    """読み辞書のエントリ一覧を返す（壊れている場合は空リスト）。"""
    return load_glossary_state(data_dir).entries


def _load_for_write(data_dir: Path) -> list[GlossaryEntry]:
    state = load_glossary_state(data_dir)
    if state.error:
        raise GlossaryCorrupt(state.error + "。手で直すか、ファイルを退避してから操作してください")
    return list(state.entries)


def save_glossary(data_dir: Path, entries: Iterable[GlossaryEntry]) -> None:
    """一時ファイル→`os.replace` で安全に保存する。"""
    path = glossary_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    payload = [e.to_dict() for e in entries]
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _index_of(entries: list[GlossaryEntry], term: str) -> int:
    key = term_key(term)
    for i, e in enumerate(entries):
        if term_key(e.term) == key:
            return i
    return -1


def list_glossary(data_dir: Path, query: str = "") -> list[dict[str, str]]:
    """読み辞書エントリの一覧を辞書リストで返す（任意の部分一致フィルタ可）。"""
    entries = load_glossary(data_dir)
    q = (query or "").strip()
    if q:
        qk = unicodedata.normalize("NFKC", q).casefold()
        entries = [
            e
            for e in entries
            if any(qk in unicodedata.normalize("NFKC", s).casefold() for s in (e.term, e.reading, e.note))
        ]
    return [e.to_dict() for e in entries]


def add_entry(data_dir: Path, term: Any, reading: Any, note: Any = "") -> dict[str, str]:
    entry = validate_entry(term, reading, note)
    with _lock:
        entries = _load_for_write(data_dir)
        if _index_of(entries, entry.term) >= 0:
            raise GlossaryExists(f"用語「{entry.term}」は既に登録されています（読みを変えるときは更新してください）")
        entries.append(entry)
        save_glossary(data_dir, entries)
    logger.info("glossary: added %r -> %r", entry.term, entry.reading)
    return entry.to_dict()


def update_entry(
    data_dir: Path,
    term: str,
    reading: Any = None,
    note: Any = None,
    *,
    new_term: Any = None,
) -> dict[str, str]:
    """既存の用語を更新する。`reading` / `note` / `new_term` のうち渡された項目を更新する。"""
    with _lock:
        entries = _load_for_write(data_dir)
        i = _index_of(entries, term)
        if i < 0:
            raise GlossaryNotFound(f"用語「{term}」は登録されていません")
        cur = entries[i]
        entry = validate_entry(
            cur.term if new_term is None else new_term,
            cur.reading if reading is None else reading,
            cur.note if note is None else note,
        )
        j = _index_of(entries, entry.term)
        if j >= 0 and j != i:
            raise GlossaryExists(f"用語「{entry.term}」は既に登録されています")
        entries[i] = entry
        save_glossary(data_dir, entries)
    logger.info("glossary: updated %r -> %r (%r)", cur.term, entry.term, entry.reading)
    return entry.to_dict()


def delete_entry(data_dir: Path, term: str) -> dict[str, str]:
    with _lock:
        entries = _load_for_write(data_dir)
        i = _index_of(entries, term)
        if i < 0:
            raise GlossaryNotFound(f"用語「{term}」は登録されていません")
        removed = entries.pop(i)
        save_glossary(data_dir, entries)
    logger.info("glossary: deleted %r", removed.term)
    return removed.to_dict()


# ---------------------------------------------------------------------------
# 照合（純関数）
# ---------------------------------------------------------------------------

_ASCII_ALNUM = "A-Za-z0-9"


def _nfkc_map(text: str) -> tuple[str, list[int]]:
    """1 文字ずつ NFKC に通し、(正規化後の文字列, 元の文字位置マップ) を返す。"""
    out: list[str] = []
    origin: list[int] = []
    for i, ch in enumerate(text):
        n = unicodedata.normalize("NFKC", ch)
        out.append(n)
        origin.extend([i] * len(n))
    return "".join(out), origin


@lru_cache(maxsize=512)
def _pattern(term_nfkc: str) -> re.Pattern[str]:
    body = re.escape(term_nfkc)
    if re.match(f"[{_ASCII_ALNUM}]", term_nfkc[0]):
        body = f"(?<![{_ASCII_ALNUM}])" + body
    if re.match(f"[{_ASCII_ALNUM}]", term_nfkc[-1]):
        body = body + f"(?![{_ASCII_ALNUM}])"
    return re.compile(body, re.IGNORECASE)


def _coerce_entry(item: GlossaryEntry | Mapping[str, Any]) -> tuple[str, str] | None:
    if isinstance(item, GlossaryEntry):
        return item.term, item.reading
    if isinstance(item, Mapping):
        t = item.get("term")
        r = item.get("reading")
        if isinstance(t, str) and isinstance(r, str) and t.strip() and r.strip():
            return t.strip(), r.strip()
    return None


def match_glossary(
    text: str,
    entries: Iterable[GlossaryEntry | Mapping[str, Any]],
) -> list[GlossaryMatch]:
    """`text` の中で読み辞書に当たる区間を返す（NFKC 正規化・長語優先・英数境界チェック・重ならない）。"""
    if not text:
        return []
    pairs: list[tuple[str, str]] = []
    for item in entries or ():
        coerced = _coerce_entry(item)
        if coerced is not None:
            pairs.append(coerced)
    if not pairs:
        return []

    norm, origin = _nfkc_map(text)
    ordered = sorted(enumerate(pairs), key=lambda p: (-len(p[1][0]), p[0]))
    taken: list[GlossaryMatch] = []
    covered = [False] * len(norm)
    for _, (raw_term, reading) in ordered:
        term = unicodedata.normalize("NFKC", raw_term).strip()
        if not term:
            continue
        for m in _pattern(term).finditer(norm):
            if m.end() == m.start() or any(covered[m.start() : m.end()]):
                continue
            for k in range(m.start(), m.end()):
                covered[k] = True
            taken.append(GlossaryMatch(origin[m.start()], origin[m.end() - 1] + 1, raw_term, reading))
    taken.sort(key=lambda g: g.start)
    return taken
