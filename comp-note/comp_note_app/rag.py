"""スタンドアロン・ローカル RAG エンジン（標準ライブラリ SQLite + zipfile XML 抽出）。

外部依存ゼロでローカルフォルダ内のテキスト／Markdown／コード／Office XML（`.docx`, `.xlsx`, `.pptx`）を
増分インデックスし、日本語 2-gram ＋ 英数トークンの BM25 で高速検索する。
"""

from __future__ import annotations

import logging
import math
import os
import re
import sqlite3
import threading
import unicodedata
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from . import tree

logger = logging.getLogger("comp_note.rag")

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
#: チャンク目標文字数とハード上限
CHUNK_TARGET_CHARS = 600
CHUNK_MAX_CHARS = 900
#: 走査深さ上限
MAX_SCAN_DEPTH = 8

_ASCII_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(
    r"[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u30fc]+"
)
_HEADING_RE = re.compile(r"^#{1,6}\s+")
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


def tokenize(text: str) -> list[str]:
    """NFKC 正規化＋英数語＋日本語文字 2-gram（1 文字語は 1-gram）へトークン化する。"""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    tokens: list[str] = []
    tokens.extend(_ASCII_WORD_RE.findall(norm))
    for run in _CJK_RUN_RE.findall(norm):
        n = len(run)
        if n == 1:
            tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
    return tokens


def chunk_text(
    text: str,
    *,
    target_chars: int = CHUNK_TARGET_CHARS,
    max_chars: int = CHUNK_MAX_CHARS,
) -> list[dict[str, Any]]:
    """見出し・空行境界を優先して約 `target_chars` 字単位に分割する。

    各要素: `{"chunk_index": int (1始まり), "start_line": int (1始まり), "end_line": int, "text": str}`。
    """
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    chunks: list[dict[str, Any]] = []
    buf: list[str] = []
    buf_start = 1
    buf_len = 0

    def flush(end_line: int) -> None:
        nonlocal buf, buf_len
        body = "\n".join(buf).strip()
        if body:
            chunks.append({
                "chunk_index": len(chunks) + 1,
                "start_line": buf_start,
                "end_line": max(buf_start, end_line),
                "text": body,
            })
        buf = []
        buf_len = 0

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        is_heading = bool(_HEADING_RE.match(line))
        is_blank = not stripped

        # 見出しが来たら、既に十分な内容があればそこで区切る
        if is_heading and buf and buf_len >= target_chars // 3:
            flush(lineno - 1)
            buf_start = lineno

        # 空行が来て目標サイズを超えていれば区切る
        if is_blank and buf and buf_len >= target_chars:
            flush(lineno - 1)
            buf_start = lineno + 1
            continue

        if not buf:
            if is_blank:
                buf_start = lineno + 1
                continue
            buf_start = lineno

        buf.append(line)
        buf_len += len(line) + 1

        # ハード上限に達したら強制フラッシュ
        if buf_len >= max_chars:
            flush(lineno)
            buf_start = lineno + 1

    if buf:
        flush(len(lines))

    return chunks


class RagEngine:
    """SQLite 永続化・スレッド安全なスタンドアロンローカル RAG エンジン。"""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)
        self._db_dir = self._data_dir / "rag"
        self._db_path = self._db_dir / "index.sqlite3"
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self._db_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS folders (
                folder_key TEXT PRIMARY KEY,
                folder_path TEXT NOT NULL,
                last_scan TEXT,
                total INTEGER NOT NULL DEFAULT 0,
                indexed INTEGER NOT NULL DEFAULT 0,
                pending INTEGER NOT NULL DEFAULT 0,
                error INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'not_started',
                error_msg TEXT
            );
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_key TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                status TEXT NOT NULL,
                error_msg TEXT,
                UNIQUE(folder_key, rel_path)
            );
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL,
                folder_key TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                text TEXT NOT NULL,
                token_len INTEGER NOT NULL,
                FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS postings (
                token TEXT NOT NULL,
                chunk_id INTEGER NOT NULL,
                tf INTEGER NOT NULL,
                PRIMARY KEY(token, chunk_id),
                FOREIGN KEY(chunk_id) REFERENCES chunks(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_files_folder ON files(folder_key);
            CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_folder ON chunks(folder_key);
            CREATE INDEX IF NOT EXISTS idx_postings_token ON postings(token);
            CREATE INDEX IF NOT EXISTS idx_postings_chunk ON postings(chunk_id);
            """
        )
        conn.commit()
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _scan_files(self, folder: Path) -> dict[str, tuple[Path, int, int]]:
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

    def index_folder(self, folder_path: Path, *, full: bool = False) -> dict[str, Any]:
        """フォルダを増分スキャン（`full=True` なら全再構築）して SQLite 索引を更新する。"""
        folder = Path(folder_path).resolve()
        fkey = tree.norm_key(folder)
        if not folder.is_dir():
            return {
                "path": str(folder),
                "name": folder.name or str(folder),
                "status": "error",
                "indexed": 0,
                "total": 0,
                "pending": 0,
                "error": 1,
                "last_scan": _now_iso(),
                "usable": False,
                "reason": f"フォルダが見つかりません: {folder}",
            }

        disk_files = self._scan_files(folder)
        now = _now_iso()

        with self._lock:
            conn = self._connect()
            if full:
                conn.execute("DELETE FROM files WHERE folder_key = ?", (fkey,))

            existing_rows = conn.execute(
                "SELECT id, rel_path, mtime_ns, size, status FROM files WHERE folder_key = ?",
                (fkey,),
            ).fetchall()
            existing = {r["rel_path"]: r for r in existing_rows}

            # 削除されたファイルを掃除
            removed = [r["id"] for rel, r in existing.items() if rel not in disk_files]
            if removed:
                conn.executemany("DELETE FROM files WHERE id = ?", [(fid,) for fid in removed])

            indexed_count = 0
            error_count = 0

            for rel, (abs_path, mtime_ns, size) in sorted(disk_files.items()):
                prev = existing.get(rel)
                if (
                    not full
                    and prev is not None
                    and prev["mtime_ns"] == mtime_ns
                    and prev["size"] == size
                    and prev["status"] == "indexed"
                ):
                    indexed_count += 1
                    continue

                if size > MAX_FILE_BYTES:
                    self._upsert_file_status(
                        conn, fkey, rel, mtime_ns, size, "error", f"サイズ上限超過 ({size} bytes)"
                    )
                    error_count += 1
                    continue

                try:
                    content = extract_text(abs_path)
                    chunks = chunk_text(content)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("rag: failed to extract %s: %s", abs_path, exc)
                    self._upsert_file_status(conn, fkey, rel, mtime_ns, size, "error", str(exc))
                    error_count += 1
                    continue

                file_id = self._upsert_file_status(conn, fkey, rel, mtime_ns, size, "indexed", None)
                conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))

                for ch in chunks:
                    toks = tokenize(ch["text"])
                    cur = conn.execute(
                        """
                        INSERT INTO chunks(file_id, folder_key, rel_path, chunk_index, start_line, end_line, text, token_len)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            file_id,
                            fkey,
                            rel,
                            ch["chunk_index"],
                            ch["start_line"],
                            ch["end_line"],
                            ch["text"],
                            len(toks),
                        ),
                    )
                    chunk_id = cur.lastrowid
                    if toks and chunk_id is not None:
                        tf_map = Counter(toks)
                        conn.executemany(
                            "INSERT INTO postings(token, chunk_id, tf) VALUES (?, ?, ?)",
                            [(tok, chunk_id, tf) for tok, tf in tf_map.items()],
                        )
                indexed_count += 1

            total = len(disk_files)
            status = "ready"
            conn.execute(
                """
                INSERT INTO folders(folder_key, folder_path, last_scan, total, indexed, pending, error, status, error_msg)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, NULL)
                ON CONFLICT(folder_key) DO UPDATE SET
                    folder_path = excluded.folder_path,
                    last_scan = excluded.last_scan,
                    total = excluded.total,
                    indexed = excluded.indexed,
                    pending = 0,
                    error = excluded.error,
                    status = excluded.status,
                    error_msg = NULL
                """,
                (fkey, str(folder), now, total, indexed_count, error_count, status),
            )
            conn.commit()

        return {
            "path": str(folder),
            "name": folder.name or str(folder),
            "status": status,
            "indexed": indexed_count,
            "total": total,
            "pending": 0,
            "error": error_count,
            "last_scan": now,
            "usable": True,
        }

    @staticmethod
    def _upsert_file_status(
        conn: sqlite3.Connection,
        folder_key: str,
        rel_path: str,
        mtime_ns: int,
        size: int,
        status: str,
        error_msg: str | None,
    ) -> int:
        row = conn.execute(
            "SELECT id FROM files WHERE folder_key = ? AND rel_path = ?",
            (folder_key, rel_path),
        ).fetchone()
        if row is not None:
            fid = int(row["id"])
            conn.execute(
                "UPDATE files SET mtime_ns = ?, size = ?, status = ?, error_msg = ? WHERE id = ?",
                (mtime_ns, size, status, error_msg, fid),
            )
            return fid
        cur = conn.execute(
            """
            INSERT INTO files(folder_key, rel_path, mtime_ns, size, status, error_msg)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (folder_key, rel_path, mtime_ns, size, status, error_msg),
        )
        return int(cur.lastrowid)

    def folder_status(self, folder_path: Path) -> dict[str, Any]:
        """フォルダの索引状態を返す。未索引なら `status='not_started'`。"""
        folder = Path(folder_path)
        resolved = folder.resolve() if folder.exists() else folder
        fkey = tree.norm_key(resolved)
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT * FROM folders WHERE folder_key = ?",
                (fkey,),
            ).fetchone()
        if row is None:
            return {
                "path": str(resolved),
                "name": resolved.name or str(resolved),
                "status": "not_started",
                "indexed": 0,
                "total": 0,
                "pending": 0,
                "error": 0,
                "last_scan": None,
                "usable": resolved.is_dir(),
            }
        out: dict[str, Any] = {
            "path": str(resolved),
            "name": resolved.name or str(resolved),
            "status": str(row["status"]),
            "indexed": int(row["indexed"]),
            "total": int(row["total"]),
            "pending": int(row["pending"]),
            "error": int(row["error"]),
            "last_scan": row["last_scan"],
            "usable": resolved.is_dir() and row["status"] != "error",
        }
        if row["error_msg"]:
            out["reason"] = str(row["error_msg"])
        return out

    def file_statuses(self, folder_path: Path) -> dict[str, str]:
        """`{rel_path: "indexed"|"pending"|"error"}` を返す。"""
        fkey = tree.norm_key(folder_path)
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT rel_path, status FROM files WHERE folder_key = ?",
                (fkey,),
            ).fetchall()
        return {str(r["rel_path"]): str(r["status"]) for r in rows}

    def remove_folder(self, folder_path: Path) -> None:
        """指定フォルダの索引を DB から除去する。"""
        fkey = tree.norm_key(folder_path)
        with self._lock:
            conn = self._connect()
            conn.execute("DELETE FROM files WHERE folder_key = ?", (fkey,))
            conn.execute("DELETE FROM folders WHERE folder_key = ?", (fkey,))
            conn.commit()

    def search(
        self,
        query: str,
        *,
        folders: list[Path],
        excluded: set[str] | None = None,
        top_k: int = 8,
    ) -> list[dict[str, Any]]:
        """登録済みフォルダから BM25 で検索し、除外ファイルを省いて上位 `top_k` 件を返す。"""
        q_tokens = list(dict.fromkeys(tokenize(query)))
        if not q_tokens or not folders or top_k <= 0:
            return []

        folder_map: dict[str, str] = {}
        for f in folders:
            resolved = Path(f).resolve()
            folder_map[tree.norm_key(resolved)] = str(resolved)
        fkeys = list(folder_map.keys())
        excluded_norm = set(excluded or ())

        with self._lock:
            conn = self._connect()
            ph_f = ",".join("?" for _ in fkeys)

            # 対象フォルダの全チャンク数と平均長を取得（除外ファイルを除いた母集団）
            chunk_rows = conn.execute(
                f"SELECT id, folder_key, rel_path, token_len FROM chunks WHERE folder_key IN ({ph_f})",
                fkeys,
            ).fetchall()

            valid_chunks: dict[int, int] = {}
            for r in chunk_rows:
                ex_key = f"{r['folder_key']}::{r['rel_path']}"
                if ex_key in excluded_norm:
                    continue
                valid_chunks[int(r["id"])] = int(r["token_len"])

            n_docs = len(valid_chunks)
            if n_docs == 0:
                return []
            avgdl = sum(valid_chunks.values()) / n_docs if n_docs else 1.0
            if avgdl <= 0:
                avgdl = 1.0

            ph_t = ",".join("?" for _ in q_tokens)
            posting_rows = conn.execute(
                f"""
                SELECT p.token, p.chunk_id, p.tf
                FROM postings p
                JOIN chunks c ON c.id = p.chunk_id
                WHERE p.token IN ({ph_t}) AND c.folder_key IN ({ph_f})
                """,
                [*q_tokens, *fkeys],
            ).fetchall()

            # トークンごとの DF とポスティングを集計（除外チャンクは除く）
            token_postings: dict[str, list[tuple[int, int]]] = {}
            for r in posting_rows:
                cid = int(r["chunk_id"])
                if cid not in valid_chunks:
                    continue
                token_postings.setdefault(str(r["token"]), []).append((cid, int(r["tf"])))

            if not token_postings:
                return []

            k1 = 1.5
            b = 0.75
            scores: dict[int, float] = {}
            for _tok, plist in token_postings.items():
                df = len(plist)
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                for cid, tf in plist:
                    dl = valid_chunks[cid]
                    denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
                    scores[cid] = scores.get(cid, 0.0) + idf * ((tf * (k1 + 1.0)) / denom)

            top_ids = sorted(scores.keys(), key=lambda cid: scores[cid], reverse=True)[:top_k]
            if not top_ids:
                return []

            ph_c = ",".join("?" for _ in top_ids)
            detail_rows = conn.execute(
                f"""
                SELECT id, folder_key, rel_path, chunk_index, start_line, end_line, text
                FROM chunks
                WHERE id IN ({ph_c})
                """,
                top_ids,
            ).fetchall()
            detail_map = {int(r["id"]): r for r in detail_rows}

        hits: list[dict[str, Any]] = []
        for cid in top_ids:
            r = detail_map.get(cid)
            if r is None:
                continue
            rel = str(r["rel_path"])
            cidx = int(r["chunk_index"])
            hits.append({
                "folder": folder_map.get(str(r["folder_key"]), str(r["folder_key"])),
                "file": rel,
                "chunk_index": cidx,
                "start_line": int(r["start_line"]),
                "end_line": int(r["end_line"]),
                "score": round(scores[cid], 4),
                "citation": f"[source: {rel}#{cidx}]",
                "text": str(r["text"]),
            })
        return hits
