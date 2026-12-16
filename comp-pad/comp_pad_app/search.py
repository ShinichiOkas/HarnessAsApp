"""メモ箱を探す。GUI の「探す」と MCP の `comp_pad_entries` が同じ物を使う。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from .attachments import Attachments
from .board import INBOX, category_label, title
from .reading import is_image

KINDS = ("image", "file", "text")
QUERY_MAX = 200
LIMIT_DEFAULT = 50
LIMIT_MAX = 200
_SNIPPET_WIDTH = 40
_MATCHES_MAX = 5
_MONTH = re.compile(r"\d{4}-\d{2}")
#: 期間の端。書いた所までで比べるので、`2026-07` も `2026-07-18T12:30` も端を含む
_BOUND = re.compile(r"\d{4}-\d{2}(-\d{2}(T\d{2}:\d{2}(:\d{2})?)?)?")
#: AI に渡す盤の要約に載せる件数。全部は `comp_pad_entries` で読む
_LLM_UNSORTED = 50
_LLM_RECENT = 20
#: 未分類のメモ 1 件を要約に載せる字数。本文の長さに上限は無いので、長い物は focus で読む
_LLM_TEXT = 4_000


def split_terms(query: str) -> list[str]:
    """空白（全角も）で区切った語。すべてを含むメモだけが当たる。"""
    return query.split()


def kinds_of(entry: dict[str, Any]) -> list[str]:
    kinds = {"image" if is_image(Path(a["filename"])) else "file" for a in entry["attachments"]}
    return sorted(kinds, reverse=True) or ["text"]  # 画像が先


def _searched(entry: dict[str, Any], files: Attachments) -> Iterator[tuple[str, dict[str, str], str]]:
    """検索が見る文字を (どこ, 添付, 中身) で: 本文、添付の名前、添付から読み取った文字。"""
    if entry["text"]:
        yield "text", {}, entry["text"]
    for a in entry["attachments"]:
        yield "name", a, a["filename"]
        if text := files.text(a["path"]):
            yield "ocr" if is_image(Path(a["filename"])) else "file_text", a, text


def any_of(terms: list[str]) -> re.Pattern[str]:
    """どれか 1 語。長い語を先に試すので、抜粋の始まりが短い語に取られない。"""
    return re.compile("|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True)), re.IGNORECASE)


def _match(entry: dict[str, Any], files: Attachments, terms: list[str]) -> list[dict[str, str]] | None:
    """どの語もどこかに当たれば、当たった所の並び。1 つでも外れたら None。"""
    if not terms:
        return []
    texts = [text for _, _, text in _searched(entry, files)]
    if all(any(p.search(text) for text in texts) for p in map(any_of, ([t] for t in terms))):
        return hits_of(entry, files, any_of(terms))
    return None


def hits_of(entry: dict[str, Any], files: Attachments, either: re.Pattern[str]) -> list[dict[str, str]]:
    """当たった所と前後の抜粋。"""
    return [
        {"where": where, "path": a.get("path", ""), "filename": a.get("filename", ""), "snippet": _snippet(text, hit)}
        for where, a, text in _searched(entry, files) if (hit := either.search(text))
    ][:_MATCHES_MAX]


def _snippet(text: str, hit: re.Match[str]) -> str:
    """当たった所の前後を 1 行で。"""
    start, end = max(0, hit.start() - _SNIPPET_WIDTH), hit.end() + _SNIPPET_WIDTH
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


def facets(entries: list[dict[str, Any]]) -> dict[str, Any]:
    categories = Counter(e["category"] for e in entries)
    months = Counter(e["at"][:7] for e in entries)
    return {
        "categories": [{"name": n, "count": c} for n, c in sorted(categories.items(), key=lambda x: (x[0] != INBOX, -x[1], x[0]))],
        "months": [{"month": m, "count": c} for m, c in sorted(months.items(), reverse=True)],
    }


def bad_period(start: str, end: str) -> dict[str, Any] | None:
    """期間の書き方がおかしければ、その断り。"""
    for name, value in (("start", start), ("end", end)):
        try:
            if value and _BOUND.fullmatch(value):
                datetime.fromisoformat(value if len(value) > 7 else value + "-01")
                continue
        except ValueError:
            pass
        if value:
            return {"ok": False, "code": "bad_period", "message": f"{name} は YYYY-MM-DD（か YYYY-MM、YYYY-MM-DDTHH:MM）の形です: {value!r}"}
    if start and end and start > end and not start.startswith(end):
        return {"ok": False, "code": "bad_period", "message": f"期間の始まりが終わりより後です: {start} 〜 {end}"}
    return None


def within(at: str, start: str, end: str) -> bool:
    """両端を含む。時刻は、メモに書かれた地域の時刻のまま比べる（月ごとの件数や画面の表示と同じ）。"""
    return (not start or at[:len(start)] >= start) and (not end or at[:len(end)] <= end)


def view(entry: dict[str, Any], files: Attachments, matches: list[dict[str, str]]) -> dict[str, Any]:
    """画面と AI に見せる形。"""
    return {**entry, "kinds": kinds_of(entry), "attachments": [files.view(a) for a in entry["attachments"]], "matches": matches}


def _about(entry: dict[str, Any], files: Attachments, topic: re.Pattern[str]) -> bool:
    return bool(topic.search(entry["category"])) or any(topic.search(text) for _, _, text in _searched(entry, files))


def search(
    doc: dict[str, Any], files: Attachments, *, q: str = "", category: str = "", kind: str = "", month: str = "",
    start: str = "", end: str = "", topic: str = "", oldest_first: bool = False, limit: int = LIMIT_DEFAULT, offset: int = 0,
) -> dict[str, Any]:
    if len(q) > QUERY_MAX or len(topic) > QUERY_MAX:
        return {"ok": False, "code": "bad_query", "message": f"q と topic は {QUERY_MAX} 字までです。"}
    if kind and kind not in KINDS:
        return {"ok": False, "code": "bad_kind", "message": f"kind は {'・'.join(KINDS)} のどれかです。"}
    if month and not _MONTH.fullmatch(month):
        return {"ok": False, "code": "bad_month", "message": "month は YYYY-MM の形です。"}
    if refused := bad_period(start, end):
        return refused
    terms = split_terms(q)
    about = any_of([topic.strip()]) if topic.strip() else None
    hits = [
        (e, matches) for e in (doc["entries"] if oldest_first else reversed(doc["entries"]))
        if (not category or e["category"] == category)
        and (not month or e["at"].startswith(month))
        and within(e["at"], start, end)
        and (not kind or kind in kinds_of(e))
        and (about is None or _about(e, files, about))
        and (matches := _match(e, files, terms)) is not None
    ]
    skipped, size = max(0, offset), max(1, min(limit, LIMIT_MAX))
    page = hits[skipped:skipped + size]
    return {
        "ok": True,
        "total": len(hits),
        "offset": skipped,
        "has_more": skipped + len(page) < len(hits),
        "terms": terms,
        "entries": [view(e, files, m) for e, m in page],
        **facets(doc["entries"]),
    }


def _head(entry: dict[str, Any], files: Attachments) -> str:
    text = entry["text"]
    if len(text) > _LLM_TEXT:
        text = f"{text[:_LLM_TEXT]}…\n（全 {len(text)} 字。続きは comp_pad_read(focus='{entry['id']}') で読む）"
    return _with_attachments(text, entry, files)


def _with_attachments(text: str, entry: dict[str, Any], files: Attachments) -> str:
    lines = [text] if text else []
    for a in map(files.view, entry["attachments"]):
        lines.append(f"{a['label']}: {a['filename']}" + (f" — {a['summary']}" if a["summary"] else "") + ("" if a["exists"] else "（原本なし）"))
    return "\n".join(lines)


def render_for_llm(files: Attachments, doc: dict[str, Any], focus: str = "") -> str:
    """AI に渡す要約: 既にあるカテゴリ、未分類のメモ、最近のメモ。"""
    entries = doc["entries"]
    picked = next((e for e in entries if focus and e["id"] == focus), None)
    if picked is not None:
        return f"[{picked['id']}] {picked['at']} {category_label(picked['category'])}\n{_with_attachments(picked['text'], picked, files)}"
    unsorted = [e for e in entries if e["category"] == INBOX]
    names = [f"{c['name']}（{c['count']}）" for c in facets(entries)["categories"] if c["name"] != INBOX]
    lines = [f"メモ箱: {len(entries)} 件（未分類 {len(unsorted)} 件）", "既存カテゴリ: " + ("・".join(names) or "まだ無し")]
    if unsorted:
        lines.append("\n## 未分類（仕分け待ち・古い順）")
        lines += [f"- [{e['id']}] {e['at']}\n  " + _head(e, files).replace("\n", "\n  ") for e in unsorted[:_LLM_UNSORTED]]
        if len(unsorted) > _LLM_UNSORTED:
            lines.append(f"（ほか {len(unsorted) - _LLM_UNSORTED} 件。comp_pad_entries(category='{INBOX}') で読む）")
    recent = [e for e in reversed(entries) if e["category"] != INBOX][:_LLM_RECENT]
    if recent:
        lines.append("\n## 仕分け済みの最近のメモ（1 行だけ。全文と検索は comp_pad_entries）")
        lines += [f"- [{e['id']}] {e['at']} {e['category']}: {title(e)}" for e in recent]
    return "\n".join(lines)
