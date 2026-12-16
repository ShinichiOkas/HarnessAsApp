"""箱と、月とカテゴリごとの Markdown（`notes_md.py` の形）の行き来。

書き出しは毎回新しいフォルダーを作る（`notes/` と、添付を写した `attachments/`）。前からある物には書かない。
取り込みは、以前のメモのフォルダーを読むだけで、元のファイルは変えない。何度取り込んでも増えないように、
メモの id を時刻と中身から決め、箱の中で仕分け直したり本文を直したりした後でも、同じメモだと分かるようにする。
"""

from __future__ import annotations

import asyncio
import filecmp
import hashlib
import logging
import os
import re
import shutil
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from comp_sdk import App, ToolRefused, no_doc_message
from comp_sdk.files import replacing, safe_stem, write_atomic

from . import board as B
from . import notes_md as M
from .attachments import FOLDER, OCR_HEADING, AttachmentError, Attachments, summarize
from .reading import is_image, join_saved_ocr_text

logger = logging.getLogger(__name__)

_MONTH = re.compile(r"\d{4}-\d{2}")
#: Windows の OCR が日本語を 1 文字ずつ空白で刻んだ跡。AI が読んだ文には出ない形
_SPLIT = re.compile(r"[぀-ヿ一-鿿] [぀-ヿ一-鿿] [぀-ヿ一-鿿]")
_LISTED = 20


class Transfer:
    def __init__(self, app: App, files: Attachments, first_doc: str) -> None:
        self._app = app
        self._files = files
        self._first_doc = first_doc
        self._lock = asyncio.Lock()

    async def export(self, folder: str = "") -> dict[str, Any]:
        """箱の全部を、`folder`（無ければ住み家の `exports/`）の中の新しいフォルダーに書き出す。"""
        snap = self._app.board.snapshot()
        if snap is None:
            return self._no_doc()
        into = _given(folder) if folder.strip() else self._app.home.exports_dir
        return await asyncio.to_thread(write_out, snap.doc, self._files, into, snap.name)

    async def bring_in(self, folder: str, *, dry_run: bool, by: Any) -> dict[str, Any]:
        """以前のメモを今の箱に足す。`dry_run` なら、何が入るかを数えるだけで何も書かない。"""
        async with self._lock:
            source = await asyncio.to_thread(Source.find, folder)
            if not dry_run:
                await self._app.home.ensure_first_doc(self._first_doc)
            snap = self._app.board.snapshot()
            if snap is None and not dry_run:
                return self._no_doc()
            plan = await asyncio.to_thread(Plan, source, self._files)
            new = plan.new_notes(snap.doc if snap else B.empty())
            report = {"dry_run": dry_run, **plan.report(len(new)), "failed": []}
            if dry_run:
                return {"ok": True, **report, "message": "まだ何も取り込んでいません（試し実行）。"}
            await asyncio.to_thread(plan.copy)
            snap = self._app.board.snapshot()  # 写している間に、人や AI が箱を変えたかもしれない
            if snap is None:
                return self._no_doc()
            new = plan.new_notes(snap.doc)
            report["notes"]["added"], report["notes"]["already"] = len(new), len(plan.notes) - len(new)
            if new:
                done = await self._app.board.apply(
                    [{"action": "add_entry", **n} for n in new], snap.revision, by=by, note=f"以前のメモの取り込み: {source.root}")
                if not done.ok:
                    return done.to_json()
                report["failed"] = [{"at": f.op["at"], "head": B.title(f.op), "reason": f.reason} for f in done.failures]
                report["notes"]["added"] -= len(done.failures)
            logger.info("Took in %d notes from %s (%d were already there)", report["notes"]["added"], source.root, report["notes"]["already"])
            return {"ok": True, **report, "message": f"{report['notes']['added']} 件を取り込みました。"}

    def _no_doc(self) -> dict[str, Any]:
        return {"ok": False, "code": "no_doc", "message": no_doc_message(self._app.manifest.tool_prefix)}


def _given(folder: str) -> Path:
    path = Path(folder.strip().strip('"'))
    if not path.is_absolute():
        raise ToolRefused("フォルダーは、ドライブ名などから始まる完全な場所で指定してください。")
    return path


# ------------------------------------------------------------ 書き出す
def write_out(doc: dict[str, Any], files: Attachments, into: Path, name: str) -> dict[str, Any]:
    try:
        out = _new_folder(into, f"{safe_stem(name, 'メモ箱')} {datetime.now():%Y-%m-%d %H%M%S}")
    except OSError as exc:
        raise ToolRefused(f"書き出し先にフォルダーを作れません（{exc}）。") from exc
    try:
        written = _write_out(doc, files, out)
    except OSError as exc:
        logger.warning("Export to %s failed", out, exc_info=True)
        shutil.rmtree(out, ignore_errors=True)
        raise ToolRefused(f"書き出せませんでした（{exc}）。") from exc
    logger.info("Exported %d notes to %s", written["count"], out)
    return {"ok": True, "folder": str(out), **written}


def _new_folder(into: Path, name: str) -> Path:
    into.mkdir(parents=True, exist_ok=True)
    out, n = into / name, 0
    while True:
        try:
            out.mkdir()
            return out
        except FileExistsError:
            n += 1
            out = into / f"{name}_{n}"


def _write_out(doc: dict[str, Any], files: Attachments, out: Path) -> dict[str, Any]:
    months: dict[tuple[str, str], list[M.Memo]] = defaultdict(list)
    names: dict[str, str] = {}
    missing: set[str] = set()
    copied: set[str] = set()
    undated = []
    for e in doc["entries"]:
        try:
            at = datetime.fromisoformat(e["at"]).astimezone(M.JST)
        except ValueError:
            undated.append(e["id"])
            continue
        stem = safe_stem(e["category"], "未分類")
        stem = names.setdefault(stem.casefold(), stem)  # 大文字と小文字だけが違う名前は、同じファイルになる OS がある
        links = tuple(_hand_over(a, files, out, copied, missing) for a in e["attachments"])
        months[f"{at:%Y-%m}", stem].append(M.Memo(at, e["text"], links))
    for (month, category), memos in months.items():
        memos.sort(key=lambda m: m.at)
        text = M.write(category, memos).replace("\n", os.linesep)
        write_atomic(out / "notes" / month / f"{category}.md", text.encode("utf-8"))
    (out / "notes").mkdir(exist_ok=True)
    return {"count": sum(map(len, months.values())), "files": len(months), "attachments": len(copied),
            "missing": sorted(missing), "undated": undated}


def _hand_over(a: dict[str, str], files: Attachments, out: Path, copied: set[str], missing: set[str]) -> M.Link:
    """添付と読み取った文字を写し、書き出した Markdown から見た場所を返す。"""
    def hand(file: Path) -> str:
        rel = files.relative(file)
        if not (out / rel).exists():
            _copy(file, out / rel)
        return "../../" + rel

    try:
        original = hand(files.resolve(a["path"]))
        copied.add(a["path"])
    except AttachmentError:
        missing.add(a["path"])
        original = a["path"] if Path(a["path"]).is_absolute() else "../../" + a["path"]
    converted = files.converted(a["path"])
    return M.Link(a["label"] if a["label"] in M.LABELS else M.LABELS[1], original, summarize(files.text(a["path"])),
                  hand(converted) if converted else "")


def _copy(source: Path, target: Path) -> None:
    with replacing(target) as tmp:
        shutil.copy2(source, tmp)


# ------------------------------------------------------------ 取り込む
@dataclass(frozen=True)
class Source:
    """以前のメモのフォルダー。`notes/YYYY-MM/<カテゴリ>.md` と、隣の `attachments/`。"""

    root: Path
    notes: Path

    @classmethod
    def find(cls, folder: str) -> Source:
        given = _given(folder)
        if not given.is_dir():
            raise ToolRefused(f"フォルダーがありません: {given}")
        for notes in (given / "notes", given):
            if notes.is_dir() and any(p.is_dir() and _MONTH.fullmatch(p.name) for p in notes.iterdir()):
                return cls(notes.parent, notes)
        raise ToolRefused(f"{given} の中に、月ごとのメモ（notes フォルダーの中の 2026-01 のようなフォルダー）がありません。notes の入っているフォルダーを選んでください。")

    def note_files(self) -> list[Path]:
        return [md for month in sorted(self.notes.iterdir()) if month.is_dir() and _MONTH.fullmatch(month.name)
                for md in sorted(month.glob("*.md")) if md.is_file()]

    def attachment(self, link: str, beside: Path) -> str:
        """書かれた場所を、このフォルダーから見た `attachments/…` に直す。ここに無い物は空。

        メモを別の所へ移した後の古い完全な場所も、`attachments` から後ろが合えば見つける。
        """
        full = os.path.normpath(beside / link)
        parts = re.split(r"[\\/]", link)
        tails = [os.path.relpath(full, self.root)] if _inside(Path(full), self.root) else []
        tails += ["/".join(parts[i:]) for i, p in enumerate(parts) if p == FOLDER]
        for tail in tails:
            path = Path(os.path.normpath(tail)).as_posix()
            if path.startswith(FOLDER + "/") and ((self.root / path).is_file() or (self.root / (path + ".md")).is_file()):
                return path
        return ""


def _inside(path: Path, folder: Path) -> bool:
    return os.path.normcase(path).startswith(os.path.normcase(folder).rstrip("\\/") + os.sep)


@dataclass
class _File:
    """写す添付 1 件。`text` は、隣に残す読み取った文字（元のままでよければ None）。"""

    source: Path | None
    target: str
    converted: Path | None = None
    text: str | None = None


@dataclass
class Plan:
    """何を取り込むか。作るだけでは何も書かない。"""

    source: Source
    files: Attachments
    notes: list[dict[str, Any]] = field(default_factory=list)
    _copies: dict[str, _File] = field(default_factory=dict)
    _problems: list[dict[str, Any]] = field(default_factory=list)
    _missing: list[str] = field(default_factory=list)
    _renamed: list[str] = field(default_factory=list)
    _same: int = 0
    _joined: int = 0
    _fixed: int = 0

    def __post_init__(self) -> None:
        self._plan_attachments()
        seen: Counter[str] = Counter()
        for md in self.source.note_files():
            try:
                memos, broken = M.read(md.read_bytes().decode("utf-8-sig"))
            except (OSError, UnicodeDecodeError) as exc:
                self._problems.append({"file": str(md), "line": 0, "head": f"ファイルを読めません（{type(exc).__name__}）"})
                continue
            self._problems += [{"file": str(md), "line": b.line, "head": b.head} for b in broken]
            category = _category(md.stem)
            for memo in memos:
                self._joined += memo.joined
                at = memo.at.isoformat()
                what = "\0".join([at, memo.text, *(a.name for a in memo.links)])
                seen[what] += 1  # 同じ物が 2 回記録されていれば、2 件のまま残す
                self.notes.append({
                    "id": "m-" + hashlib.sha256(f"{what}\0{seen[what]}".encode("utf-8", "surrogatepass")).hexdigest()[:16],
                    "at": at, "category": category, "text": memo.text,
                    "attachments": [self._attachment(a, md.parent, memo.at) for a in memo.links],
                })

    # -------------------------------------------- 添付
    def _plan_attachments(self) -> None:
        folder = self.source.root / FOLDER
        found = sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []
        root = self.source.root.resolve()
        inside = [p for p in found if p.resolve().is_relative_to(root)]
        self._problems += [{"file": str(p), "line": 0, "head": "フォルダーの外を指すリンクです"} for p in found if p not in set(inside)]
        here = {p.relative_to(self.source.root).as_posix(): p for p in inside}
        taken: set[str] = set()
        for path, p in here.items():
            if path.endswith(".md") and path[:-3] in here:
                continue  # 読み取った文字。原本と一緒に写す
            alone = path.endswith(".md") and is_image(Path(path[:-3]))  # 原本を失った画像の文字
            converted = here.get(path + ".md")
            target, same = self._free(path, p, taken)
            taken.add(os.path.normcase(target))
            if target != path:
                self._renamed.append(target)
            copy = _File(None if same else p, target, converted)
            if alone and not same and (text := self._mended(p)):
                copy = _File(None, target[:-3], p, text)
            elif converted:
                copy.text = self._mended(converted) if is_image(p) else None
                if self.files.converted(target):
                    copy.converted = copy.text = None  # 箱の中で読み直した物を、前の文字に戻さない
            self._fixed += copy.text is not None
            self._same += same
            self._copies[path] = copy

    def _free(self, path: str, source: Path, taken: set[str]) -> tuple[str, bool]:
        """写し先と、同じ物がもうあるか。同じ名前の違う物があれば番号を付ける。"""
        p, n = Path(path), 0
        target = path
        while True:
            here = self.files.place(target)
            free = os.path.normcase(target) not in taken
            if free and here.is_file():
                mended = self._mended(source)
                if filecmp.cmp(source, here, shallow=False) or (mended is not None and mended == _read(here)):
                    return target, True
            if free and not here.exists() and not here.with_name(here.name + ".md").exists():
                return target, False
            n += 1
            target = p.with_name(f"{p.stem}_{n}{p.suffix}").as_posix()

    @staticmethod
    def _mended(converted: Path) -> str | None:
        """空白で刻まれた画像の文字を詰めた物。刻まれていなければ None。"""
        if not converted.name.endswith(".md") or not is_image(Path(converted.name[:-3])):
            return None
        text = _read(converted)
        body = text.removeprefix(OCR_HEADING)
        return text[:len(text) - len(body)] + join_saved_ocr_text(body) if _SPLIT.search(body) else None

    def _lost(self, link: M.Link, at: datetime) -> str:
        """原本も読み取った文字も無い添付の、1 行目の文字だけを残す場所。"""
        text, n = f"{OCR_HEADING}\n\n{link.summary}\n", 0
        while True:
            target = f"{FOLDER}/{at:%Y-%m-%d}/{Path(link.name).stem}{f'_{n}' * bool(n)}{Path(link.name).suffix}"
            beside = self.files.place(target + ".md")
            planned = next((f for f in self._copies.values() if os.path.normcase(f.target) == os.path.normcase(target)), None)
            if planned and planned.source is None and planned.text == text:
                return target
            if not planned and not self.files.place(target).exists():
                if not beside.exists():
                    self._copies["lost:" + target] = _File(None, target, text=text)
                    return target
                if _read(beside) == text:
                    return target
            n += 1

    def _attachment(self, link: M.Link, beside: Path, at: datetime) -> dict[str, str]:
        path = self.source.attachment(link.original, beside)
        copy = self._copies.get(path) or (self._copies.get(path + ".md") if path else None)
        if copy is None:
            self._missing.append(link.original)
            # 箱の中の無関係な物を指さないように、元の場所を残す。1 行目の文字だけはメモにあるので、探せるように残す
            lost = self._lost(link, at) if link.summary else os.path.normpath(beside / link.original)
            return {"label": link.label, "filename": link.name, "path": lost}
        target = copy.target if path in self._copies else copy.target.removesuffix(".md")
        if path not in self._copies:
            self._missing.append(link.original)
        elif link.summary and not copy.converted and copy.text is None and not self.files.converted(target):
            copy.text = f"{OCR_HEADING}\n\n{link.summary}\n"  # 文字は失われ、1 行目だけがメモに残っている
        return {"label": link.label, "filename": Path(target).name, "path": target}

    def copy(self) -> None:
        """添付を箱のデータ領域へ写す。もうある物には触らない。"""
        try:
            for f in self._copies.values():
                if f.source:
                    _copy(f.source, self.files.place(f.target))
                beside = self.files.place(f.target + ".md")
                if f.text is not None:
                    write_atomic(beside, f.text.encode("utf-8"))
                elif f.converted:
                    _copy(f.converted, beside)
        except OSError as exc:
            logger.warning("Could not copy the attachments of %s", self.source.root, exc_info=True)
            raise ToolRefused(f"添付を写せませんでした（{exc}）。メモはまだ取り込んでいません。直してからもう一度流せば、続きから写します。") from exc

    # -------------------------------------------- メモ
    def new_notes(self, doc: dict[str, Any]) -> list[dict[str, Any]]:
        """まだ箱に無いメモ。id が同じ物と、書き出した物を戻した時のように id だけが違う物は、ある物とみなす。"""
        known = {e["id"] for e in doc["entries"]}
        ours = {n["id"] for n in self.notes}
        rest = Counter(_same_note(e) for e in doc["entries"] if e["id"] not in ours)
        new = []
        for n in self.notes:
            if n["id"] in known:
                continue
            what = _same_note(n)
            if rest[what]:
                rest[what] -= 1
            else:
                new.append(n)
        return new

    def report(self, added: int) -> dict[str, Any]:
        copies = sum(f.source is not None for f in self._copies.values())
        categories = Counter(n["category"] for n in self.notes)
        days = sorted(n["at"][:10] for n in self.notes)
        return {
            "source": str(self.source.root),
            "notes": {"found": len(self.notes), "added": added, "already": len(self.notes) - added,
                      "first": days[0] if days else "", "last": days[-1] if days else "", "joined": self._joined},
            "categories": [{"name": c, "count": n} for c, n in categories.most_common()],
            "attachments": {"found": copies + self._same, "copied": copies, "already": self._same, "fixed_texts": self._fixed,
                            "renamed": self._renamed[:_LISTED], "renamed_count": len(self._renamed),
                            "missing": self._missing[:_LISTED], "missing_count": len(self._missing)},
            "unreadable": self._problems[:_LISTED],
            "unreadable_count": len(self._problems),
        }


def _read(file: Path) -> str:
    return file.read_text(encoding="utf-8", errors="replace")


def _category(stem: str) -> str:
    name = unicodedata.normalize("NFC", stem).strip()
    return B.safe_category(name)


def _same_note(e: dict[str, Any]) -> tuple[Any, ...]:
    try:
        at = datetime.fromisoformat(e["at"]).astimezone(M.JST).replace(microsecond=0)
    except ValueError:
        at = e["at"]
    text = re.sub(r"\n{3,}", "\n\n", e["text"].replace("\r\n", "\n")).strip()
    return at, text, tuple(a["filename"] for a in e["attachments"])
