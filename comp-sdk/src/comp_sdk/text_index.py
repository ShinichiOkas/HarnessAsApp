"""A searchable index of texts in one SQLite file: only what changed is read again, and Japanese needs no dictionary.

The app decides what an item is (a file, a memo) and which group it belongs to (a folder, a month).
Everything here blocks on the disk; from async code call it through `asyncio.to_thread`.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import sqlite3
import threading
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ._types import ToolRefused
from .embedding import Embedder

__all__ = ["CHUNK_MAX_CHARS", "CHUNK_TARGET_CHARS", "Chunk", "GroupStatus", "Hit", "Item", "TextIndex", "split_text", "tokenize"]

logger = logging.getLogger(__name__)

CHUNK_TARGET_CHARS = 600
CHUNK_MAX_CHARS = 900
#: `PRAGMA user_version` of the file. 0 is a file from before the version was recorded; its tables are the same.
_FORMAT_VERSION = 1
_K1, _B = 1.5, 0.75

_ASCII_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(
    r"[぀-ゟ゠-ヿ㐀-䶿一-鿿豈-﫿ー]+"
)
_HEADING_RE = re.compile(r"^#{1,6}\s+")

_SCHEMA = """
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

#: Only in the files of apps that search by meaning. The vectors are little-endian float32 of length 1.
_VECTOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors (
    chunk_id INTEGER PRIMARY KEY,
    data BLOB NOT NULL,
    FOREIGN KEY(chunk_id) REFERENCES chunks(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS vector_model (name TEXT NOT NULL, dims INTEGER NOT NULL);
"""


@dataclass(frozen=True)
class Item:
    """One text to index. `read` is called only when `stamp` differs from the indexed one; it may raise."""

    key: str
    stamp: tuple[int, int]
    read: Callable[[], str]

    @classmethod
    def of(cls, key: str, text: str) -> Item:
        """For a text already in memory; it counts as changed when its content does."""
        digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
        return cls(key, (int.from_bytes(digest[:8], "big", signed=True), len(text)), lambda: text)


@dataclass(frozen=True)
class Chunk:
    """A passage of a text. Lines count from 1."""

    start_line: int
    end_line: int
    text: str


@dataclass(frozen=True)
class Hit:
    group: str
    key: str
    #: which passage of the item, from 1
    chunk_index: int
    start_line: int
    end_line: int
    text: str
    score: float


@dataclass(frozen=True)
class GroupStatus:
    total: int
    indexed: int
    error: int
    updated_at: str


def tokenize(text: str) -> list[str]:
    """NFKC, lower case; ASCII words, and 2-grams of Japanese runs (a run of one character stays whole)."""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    tokens = _ASCII_WORD_RE.findall(norm)
    for run in _CJK_RUN_RE.findall(norm):
        tokens += [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]
    return tokens


def split_text(text: str, *, target_chars: int = CHUNK_TARGET_CHARS, max_chars: int = CHUNK_MAX_CHARS) -> list[Chunk]:
    """Passages of about `target_chars`, cut at headings and blank lines. Lines are never cut, so one may be longer."""
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    chunks: list[Chunk] = []
    buf: list[str] = []
    start, size = 1, 0

    def flush(end: int) -> None:
        nonlocal size
        body = "\n".join(buf).strip()
        if body:
            chunks.append(Chunk(start, max(start, end), body))
        buf.clear()
        size = 0

    for no, line in enumerate(lines, start=1):
        blank = not line.strip()
        if buf and _HEADING_RE.match(line) and size >= target_chars // 3:
            flush(no - 1)
        if buf and blank and size >= target_chars:
            flush(no - 1)
        if not buf:
            if blank:
                continue
            start = no
        buf.append(line)
        size += len(line) + 1
        if size >= max_chars:
            flush(no)
    if buf:
        flush(len(lines))
    return chunks


def _marks(values: Sequence[object]) -> str:
    return ",".join("?" for _ in values)


def _unit(vectors: Sequence[Sequence[float]]) -> Any:
    """As a float32 matrix whose rows have length 1, so that a product of two rows is their cosine."""
    import numpy as np

    rows = np.asarray(vectors, dtype="<f4")
    length = np.linalg.norm(rows, axis=1, keepdims=True)
    return rows / np.where(length == 0, 1, length)


class TextIndex:
    """The index in the file `path`. Thread safe; the file is opened at the first use.

    With an `embedder` it can also search by meaning: call `embed_next` until nothing is left, then `search_meaning`.
    """

    def __init__(
        self, path: Path, *, target_chars: int = CHUNK_TARGET_CHARS, max_chars: int = CHUNK_MAX_CHARS,
        embedder: Embedder | None = None,
    ) -> None:
        self.path = Path(path)
        self._embedder = embedder
        self._target_chars, self._max_chars = target_chars, max_chars
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), check_same_thread=False)
            try:
                self._prepare(conn)
            except BaseException:
                conn.close()
                raise
            self._conn = conn
        return self._conn

    def _prepare(self, conn: sqlite3.Connection) -> None:
        conn.row_factory = sqlite3.Row
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > _FORMAT_VERSION:
            raise ToolRefused(f"索引 {self.path} は新しい版の形式（{version}）で作られていて、この版（{_FORMAT_VERSION}）では使えません。")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(_SCHEMA + (_VECTOR_SCHEMA if self._embedder else ""))
        if version < _FORMAT_VERSION:
            conn.execute(f"PRAGMA user_version={_FORMAT_VERSION}")

    # --- What is in the index ---------------------------------------------
    def update(self, group: str, items: Iterable[Item], *, label: str = "", full: bool = False) -> GroupStatus:
        """Make `group` hold exactly `items`: read the new and changed ones, drop the ones not given.

        `full` reads everything again. An item whose `read` raises is recorded as an error and tried again next time.
        `label` is a name for people, kept in the file.
        """
        given = sorted(items, key=lambda item: item.key)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:  # commits, or rolls back after an exception
            if full:
                conn.execute("DELETE FROM files WHERE folder_key = ?", (group,))
            rows = conn.execute(
                "SELECT id, rel_path, mtime_ns, size, status FROM files WHERE folder_key = ?", (group,)
            ).fetchall()
            known = {r["rel_path"]: r for r in rows}
            gone = known.keys() - {item.key for item in given}
            conn.executemany("DELETE FROM files WHERE id = ?", [(known[key]["id"],) for key in gone])
            errors = 0
            for item in given:
                old = known.get(item.key)
                if old is not None and old["status"] == "indexed" and (old["mtime_ns"], old["size"]) == item.stamp:
                    continue
                errors += not self._put(conn, group, item)
            status = GroupStatus(len(given), len(given) - errors, errors, now)
            conn.execute(
                """
                INSERT INTO folders(folder_key, folder_path, last_scan, total, indexed, pending, error, status, error_msg)
                VALUES (?, ?, ?, ?, ?, 0, ?, 'ready', NULL)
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
                (group, label or group, now, status.total, status.indexed, status.error),
            )
        return status

    def _put(self, conn: sqlite3.Connection, group: str, item: Item) -> bool:
        try:
            chunks = split_text(item.read(), target_chars=self._target_chars, max_chars=self._max_chars)
        except Exception as exc:  # noqa: BLE001 - one unreadable item must not stop the others
            logger.warning("text index: could not read %s in %s: %s", item.key, group, exc)
            self._record(conn, group, item, "error", str(exc))
            return False
        file_id = self._record(conn, group, item, "indexed", None)
        conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))
        for index, chunk in enumerate(chunks, start=1):
            tokens = tokenize(chunk.text)
            cur = conn.execute(
                """
                INSERT INTO chunks(file_id, folder_key, rel_path, chunk_index, start_line, end_line, text, token_len)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (file_id, group, item.key, index, chunk.start_line, chunk.end_line, chunk.text, len(tokens)),
            )
            conn.executemany(
                "INSERT INTO postings(token, chunk_id, tf) VALUES (?, ?, ?)",
                [(token, cur.lastrowid, tf) for token, tf in Counter(tokens).items()],
            )
        return True

    @staticmethod
    def _record(conn: sqlite3.Connection, group: str, item: Item, status: str, error: str | None) -> int:
        row = conn.execute("SELECT id FROM files WHERE folder_key = ? AND rel_path = ?", (group, item.key)).fetchone()
        if row is not None:
            conn.execute(
                "UPDATE files SET mtime_ns = ?, size = ?, status = ?, error_msg = ? WHERE id = ?",
                (*item.stamp, status, error, row["id"]),
            )
            return int(row["id"])
        return conn.execute(
            "INSERT INTO files(folder_key, rel_path, mtime_ns, size, status, error_msg) VALUES (?, ?, ?, ?, ?, ?)",
            (group, item.key, *item.stamp, status, error),
        ).lastrowid

    def remove(self, group: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM files WHERE folder_key = ?", (group,))
            conn.execute("DELETE FROM folders WHERE folder_key = ?", (group,))

    def status(self, group: str) -> GroupStatus | None:
        """How the last `update` of `group` ended; None if there was none."""
        with self._lock:
            row = self._connect().execute("SELECT * FROM folders WHERE folder_key = ?", (group,)).fetchone()
        return None if row is None else GroupStatus(row["total"], row["indexed"], row["error"], row["last_scan"])

    def item_statuses(self, group: str) -> dict[str, str]:
        """`{key: "indexed" or "error"}`."""
        with self._lock:
            rows = self._connect().execute("SELECT rel_path, status FROM files WHERE folder_key = ?", (group,)).fetchall()
        return {r["rel_path"]: r["status"] for r in rows}

    # --- Searching ---------------------------------------------------------
    def search(
        self, query: str, *, groups: Sequence[str], top_k: int = 8, keep: Callable[[str, str], bool] | None = None,
    ) -> list[Hit]:
        """The passages that share the most telling words with `query` (BM25), best first.

        `keep(group, key)` leaves items out, as if they were not in the index.
        """
        tokens = list(dict.fromkeys(tokenize(query)))
        if not tokens or not groups or top_k <= 0:
            return []
        groups = list(dict.fromkeys(groups))
        with self._lock:
            conn = self._connect()
            lengths = {
                r["id"]: r["token_len"]
                for r in conn.execute(
                    f"SELECT id, folder_key, rel_path, token_len FROM chunks WHERE folder_key IN ({_marks(groups)})", groups
                )
                if keep is None or keep(r["folder_key"], r["rel_path"])
            }
            postings: dict[str, list[tuple[int, int]]] = {}
            for r in conn.execute(
                f"""
                SELECT p.token, p.chunk_id, p.tf
                FROM postings p
                JOIN chunks c ON c.id = p.chunk_id
                WHERE p.token IN ({_marks(tokens)}) AND c.folder_key IN ({_marks(groups)})
                """,
                [*tokens, *groups],
            ):
                if r["chunk_id"] in lengths:
                    postings.setdefault(r["token"], []).append((r["chunk_id"], r["tf"]))
            average = sum(lengths.values()) / len(lengths) if lengths else 0
            scores: dict[int, float] = {}
            for found in postings.values():
                idf = math.log((len(lengths) - len(found) + 0.5) / (len(found) + 0.5) + 1.0)
                for chunk_id, tf in found:
                    denom = tf + _K1 * (1.0 - _B + _B * (lengths[chunk_id] / average))
                    scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * ((tf * (_K1 + 1.0)) / denom)
            return self._hits(conn, scores, top_k)

    # --- Searching by meaning ------------------------------------------------
    def embed_next(self, groups: Sequence[str], *, limit: int = 32) -> int:
        """Give vectors to up to `limit` passages of `groups` that have none; returns how many, 0 when none is left.

        Each call is saved, and other threads can search while the model works.
        """
        embedder = self._need_embedder()
        with self._lock:
            rows = self._connect().execute(
                f"""
                SELECT c.id, c.text FROM chunks c LEFT JOIN vectors v ON v.chunk_id = c.id
                WHERE v.chunk_id IS NULL AND c.folder_key IN ({_marks(groups)}) ORDER BY c.id LIMIT ?
                """,
                [*groups, limit],
            ).fetchall()
        if not rows:
            return 0
        vectors = _unit(embedder.embed([r["text"] for r in rows]))
        with self._lock, self._connect() as conn:
            self._agree_on_model(conn, embedder.name, vectors.shape[1])
            conn.executemany(  # a passage may have been dropped meanwhile
                "INSERT OR REPLACE INTO vectors(chunk_id, data) SELECT id, ? FROM chunks WHERE id = ?",
                [(vector.tobytes(), r["id"]) for r, vector in zip(rows, vectors, strict=True)],
            )
        return len(rows)

    def without_vectors(self, groups: Sequence[str]) -> dict[str, int]:
        """`{group: passages that search_meaning cannot find yet}`, without the groups that are complete."""
        self._need_embedder()
        with self._lock:
            rows = self._connect().execute(
                f"""
                SELECT c.folder_key, count(*) FROM chunks c LEFT JOIN vectors v ON v.chunk_id = c.id
                WHERE v.chunk_id IS NULL AND c.folder_key IN ({_marks(groups)}) GROUP BY c.folder_key
                """,
                list(groups),
            ).fetchall()
        return {group: count for group, count in rows}

    def search_meaning(
        self, query: str, *, groups: Sequence[str], top_k: int = 8, keep: Callable[[str, str], bool] | None = None,
    ) -> list[Hit]:
        """The passages closest in meaning to `query`, best first; `score` is the cosine.

        There is always a closest passage, so a hit may have little to do with the query.
        """
        embedder = self._need_embedder()
        if not query.strip() or top_k <= 0:
            return []
        with self._lock:
            rows = [
                r
                for r in self._connect().execute(
                    f"""
                    SELECT c.id, c.folder_key, c.rel_path, v.data FROM chunks c JOIN vectors v ON v.chunk_id = c.id
                    WHERE c.folder_key IN ({_marks(groups)})
                    """,
                    list(groups),
                )
                if keep is None or keep(r["folder_key"], r["rel_path"])
            ]
        if not rows:
            return []
        import numpy as np

        (wanted,) = _unit(embedder.embed([query]))
        with self._lock, self._connect() as conn:
            self._agree_on_model(conn, embedder.name, len(wanted))
            matrix = np.frombuffer(b"".join(r["data"] for r in rows), dtype="<f4").reshape(len(rows), -1)
            scores = (matrix @ wanted).tolist()
            return self._hits(conn, {r["id"]: score for r, score in zip(rows, scores, strict=True)}, top_k)

    def _need_embedder(self) -> Embedder:
        if self._embedder is None:
            raise ValueError("this TextIndex was made without an embedder")
        return self._embedder

    def _agree_on_model(self, conn: sqlite3.Connection, name: str, dims: int) -> None:
        """Record the model with the first vector, and refuse any other as long as there are vectors."""
        row = conn.execute("SELECT name, dims FROM vector_model").fetchone()
        if row is not None and tuple(row) == (name, dims):
            return
        if conn.execute("SELECT 1 FROM vectors LIMIT 1").fetchone() is not None:
            made = f"{row['name']}・{row['dims']} 次元" if row is not None else "記録なし"
            raise ToolRefused(f"索引 {self.path} は別のモデル（{made}）で作られているので、{name}（{dims} 次元）では使えません。")
        conn.execute("DELETE FROM vector_model")
        conn.execute("INSERT INTO vector_model(name, dims) VALUES (?, ?)", (name, dims))

    @staticmethod
    def _hits(conn: sqlite3.Connection, scores: dict[int, float], top_k: int) -> list[Hit]:
        best = sorted(scores, key=lambda chunk_id: scores[chunk_id], reverse=True)[:top_k]
        rows = {r["id"]: r for r in conn.execute(f"SELECT * FROM chunks WHERE id IN ({_marks(best)})", best)}
        return [
            Hit(r["folder_key"], r["rel_path"], r["chunk_index"], r["start_line"], r["end_line"], r["text"], scores[i])
            for i in best
            if (r := rows.get(i)) is not None
        ]
