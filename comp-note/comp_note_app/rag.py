"""資料フォルダの索引と検索。走査と本文の抽出だけを持ち、索引そのものは `comp_sdk.text_index` に任せる。

索引の集まりはフォルダ、項目はファイル（`rel_path`）。外部依存ゼロで、テキスト／Markdown／コード／
Office XML（`.docx`, `.xlsx`, `.pptx`）を読む。
"""

from __future__ import annotations

import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from comp_sdk.text_index import Item, TextIndex

from . import tree

#: テキスト／Markdown／コードとして索引する拡張子
TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".md", ".markdown", ".txt", ".rst",
    ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".log",
    ".html", ".xml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".cpp", ".h", ".cs",
    ".sql", ".sh", ".ps1", ".bat",
})

#: Office Open XML として本文抽出する拡張子
OFFICE_EXTENSIONS: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx"})

#: 索引対象の全拡張子
SUPPORTED_EXTENSIONS: frozenset[str] = TEXT_EXTENSIONS | OFFICE_EXTENSIONS

#: 1 ファイルの最大サイズ（10 MB）
MAX_FILE_BYTES = 10 * 1024 * 1024
#: 走査深さ上限
MAX_SCAN_DEPTH = 8

_SLIDE_NUM_RE = re.compile(r"slide(\d+)\.xml$", re.IGNORECASE)
_SHEET_NUM_RE = re.compile(r"sheet(\d+)\.xml$", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _local_name(tag: str) -> str:
    """XML 要素タグ名から名前空間プレフィックスを除いたローカル名を返す。"""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _extract_docx(path: Path) -> str:
    """`.docx` の `word/document.xml` から段落単位で本文を抽出する。"""
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
    lines: list[str] = []
    for elem in root.iter():
        if _local_name(elem.tag) == "p":
            parts: list[str] = []
            for child in elem.iter():
                lname = _local_name(child.tag)
                if lname == "t" and child.text:
                    parts.append(child.text)
                elif lname == "tab":
                    parts.append("\t")
                elif lname == "br":
                    parts.append("\n")
            line = "".join(parts).strip()
            if line:
                lines.append(line)
    return "\n\n".join(lines)


def _extract_xlsx(path: Path) -> str:
    """`.xlsx` の共有文字列と各ワークシートから行テキストを抽出する。"""
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if _local_name(si.tag) == "si":
                    t_parts = [
                        c.text for c in si.iter()
                        if _local_name(c.tag) == "t" and c.text
                    ]
                    shared.append("".join(t_parts))

        sheets = [n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
        sheets.sort(key=lambda n: int(m.group(1)) if (m := _SHEET_NUM_RE.search(n)) else 0)

        sections: list[str] = []
        for sname in sheets:
            wroot = ET.fromstring(zf.read(sname))
            sheet_lines: list[str] = [f"# {Path(sname).stem}"]
            for row in wroot.iter():
                if _local_name(row.tag) != "row":
                    continue
                cells: list[str] = []
                for cell in row:
                    if _local_name(cell.tag) != "c":
                        continue
                    ctype = cell.attrib.get("t", "")
                    val = ""
                    if ctype == "s":
                        for child in cell:
                            if _local_name(child.tag) == "v" and child.text:
                                try:
                                    idx = int(child.text)
                                    val = shared[idx] if 0 <= idx < len(shared) else ""
                                except ValueError:
                                    val = ""
                    elif ctype == "inlineStr":
                        val = "".join(
                            c.text for c in cell.iter()
                            if _local_name(c.tag) == "t" and c.text
                        )
                    else:
                        for child in cell:
                            if _local_name(child.tag) == "v" and child.text:
                                val = child.text
                                break
                    val = val.strip()
                    if val:
                        cells.append(val)
                if cells:
                    sheet_lines.append("\t".join(cells))
            if len(sheet_lines) > 1:
                sections.append("\n".join(sheet_lines))
    return "\n\n".join(sections)


def _extract_pptx(path: Path) -> str:
    """`.pptx` の各スライド XML からテキストを抽出する。"""
    with zipfile.ZipFile(path, "r") as zf:
        slides = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
        slides.sort(key=lambda n: int(m.group(1)) if (m := _SLIDE_NUM_RE.search(n)) else 0)
        sections: list[str] = []
        for sname in slides:
            sroot = ET.fromstring(zf.read(sname))
            slide_no = m.group(1) if (m := _SLIDE_NUM_RE.search(sname)) else Path(sname).stem
            lines: list[str] = [f"## Slide {slide_no}"]
            for elem in sroot.iter():
                if _local_name(elem.tag) == "p":
                    parts = [
                        c.text for c in elem.iter()
                        if _local_name(c.tag) == "t" and c.text
                    ]
                    line = "".join(parts).strip()
                    if line:
                        lines.append(line)
            if len(lines) > 1:
                sections.append("\n".join(lines))
    return "\n\n".join(sections)


def extract_text(path: Path) -> str:
    """対応拡張子のファイルから UTF-8 テキストを抽出する。非対応や破損時は例外を送出する。"""
    ext = path.suffix.lower()
    if ext == ".docx":
        return _extract_docx(path)
    if ext == ".xlsx":
        return _extract_xlsx(path)
    if ext == ".pptx":
        return _extract_pptx(path)
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        raise ValueError("バイナリファイルのため索引対象外です")
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _scan_files(folder: Path) -> dict[str, tuple[Path, int, int]]:
    """フォルダ配下の対応ファイルを `{rel_path: (abs_path, mtime_ns, size)}` で列挙する。"""
    base = folder.resolve()
    found: dict[str, tuple[Path, int, int]] = {}

    def walk(current: Path, depth: int) -> None:
        if depth > MAX_SCAN_DEPTH:
            return
        try:
            entries = list(os.scandir(current))
        except OSError:
            return
        for de in entries:
            try:
                is_dir = de.is_dir()
            except OSError:
                continue
            if tree.is_hidden_name(de.name, is_dir):
                continue
            try:
                resolved = Path(de.path).resolve()
                rel = resolved.relative_to(base)
            except (ValueError, OSError):
                continue
            if is_dir:
                walk(resolved, depth + 1)
            else:
                if resolved.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    continue
                try:
                    st = de.stat()
                except OSError:
                    continue
                rel_posix = rel.as_posix()
                found[rel_posix] = (resolved, st.st_mtime_ns, st.st_size)

    walk(base, 0)
    return found


def _item(rel_path: str, path: Path, mtime_ns: int, size: int) -> Item:
    def read() -> str:
        if size > MAX_FILE_BYTES:
            raise ValueError(f"サイズ上限超過 ({size} bytes)")
        return extract_text(path)

    return Item(rel_path, (mtime_ns, size), read)


def _status(folder: Path, status: str, **fields: Any) -> dict[str, Any]:
    """`folder` の索引状態。書かない欄は、まだ索引が無いときの値になる。"""
    return {
        "path": str(folder),
        "name": folder.name or str(folder),
        "status": status,
        "indexed": 0,
        "total": 0,
        "pending": 0,
        "error": 0,
        "last_scan": None,
        "usable": folder.is_dir(),
        **fields,
    }


class RagEngine:
    """資料フォルダの増分索引と、引用付きの検索。"""

    def __init__(self, data_dir: Path) -> None:
        self._index = TextIndex(Path(data_dir) / "rag" / "index.sqlite3")

    def close(self) -> None:
        self._index.close()

    def index_folder(self, folder_path: Path, *, full: bool = False) -> dict[str, Any]:
        """フォルダを増分スキャン（`full=True` なら全再構築）して索引を更新する。"""
        folder = Path(folder_path).resolve()
        if not folder.is_dir():
            return _status(folder, "error", error=1, last_scan=_now_iso(), reason=f"フォルダが見つかりません: {folder}")
        items = [_item(rel, *found) for rel, found in _scan_files(folder).items()]
        done = self._index.update(tree.norm_key(folder), items, label=str(folder), full=full)
        return _status(
            folder, "ready", indexed=done.indexed, total=done.total, error=done.error, last_scan=done.updated_at, usable=True
        )

    def folder_status(self, folder_path: Path) -> dict[str, Any]:
        """フォルダの索引状態を返す。未索引なら `status='not_started'`。"""
        folder = Path(folder_path)
        resolved = folder.resolve() if folder.exists() else folder
        done = self._index.status(tree.norm_key(resolved))
        if done is None:
            return _status(resolved, "not_started")
        return _status(resolved, "ready", indexed=done.indexed, total=done.total, error=done.error, last_scan=done.updated_at)

    def file_statuses(self, folder_path: Path) -> dict[str, str]:
        """`{rel_path: "indexed"|"error"}` を返す。"""
        return self._index.item_statuses(tree.norm_key(folder_path))

    def remove_folder(self, folder_path: Path) -> None:
        """指定フォルダの索引を除去する。"""
        self._index.remove(tree.norm_key(folder_path))

    def search(
        self,
        query: str,
        *,
        folders: list[Path],
        excluded: set[str] | None = None,
        top_k: int = 8,
    ) -> list[dict[str, Any]]:
        """登録済みフォルダから検索し、除外ファイルを省いて上位 `top_k` 件を返す。"""
        paths = {tree.norm_key(folder): str(folder) for folder in (Path(f).resolve() for f in folders)}
        left_out = excluded or set()
        hits = self._index.search(
            query, groups=list(paths), top_k=top_k, keep=lambda group, rel: f"{group}::{rel}" not in left_out
        )
        return [
            {
                "folder": paths[hit.group],
                "file": hit.key,
                "chunk_index": hit.chunk_index,
                "start_line": hit.start_line,
                "end_line": hit.end_line,
                "score": round(hit.score, 4),
                "citation": f"[source: {hit.key}#{hit.chunk_index}]",
                "text": hit.text,
            }
            for hit in hits
        ]
