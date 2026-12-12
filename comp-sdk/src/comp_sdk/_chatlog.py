"""Per-document chat log (`data_dir/scribe/chats/<doc_id>.jsonl`).

Always stored under `data_dir/scribe/chats/` regardless of whether the home is
`workspace` or `scratchpad`, keeping user workspaces clean of chat metadata.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._ports import Clock, Pulse
from ._types import (
    BOARD_EVENT_WINDOW,
    CHAT_FILE_ROTATE,
    CHAT_FORMAT,
    CHAT_KINDS,
    READ_CHAT_DEFAULT,
    SCRIBE_DIR,
    SPEAKERS,
    Author,
    ChatLine,
    Home,
    Speaker,
    iso_at,
)

_DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_FORMAT_FAMILY = CHAT_FORMAT.rsplit("/", 1)[0] + "/"

BOARD_EVENT_HEADS: dict[str, str] = {
    "human": "人が直接書きました",
    "agent": "AI が書きました",
    "external": "外から書き換えられました",
}

_LINE_FIELDS = ("kind", "by", "materials", "turn", "revision", "applied", "failed", "dropped", "upto")


class ChatLogError(Exception):
    """Raised when an existing chat record cannot be read or uses a newer unsupported format."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ChatHeader:
    doc_id: str
    name: str
    home: Home

    def to_json(self) -> dict[str, Any]:
        return {
            "format": CHAT_FORMAT,
            "doc_id": self.doc_id,
            "doc": {"name": self.name, "home": self.home.to_json()},
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "ChatHeader":
        doc = d.get("doc")
        if not isinstance(doc, Mapping):
            raise ValueError("missing doc field")
        return cls(
            doc_id=str(d["doc_id"]),
            name=str(doc["name"]),
            home=Home.from_json(doc["home"]),
        )


def _store_read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _store_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _store_append(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as fh:
        fh.write(data)


def _store_names(folder: Path) -> list[str]:
    return [p.name for p in folder.iterdir()] if folder.is_dir() else []


def _encode(obj: dict[str, Any]) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


@dataclass
class _Group:
    by: Author
    first_mono: float
    first_at: float
    first_rev: int
    last_rev: int
    summaries: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    timer: "asyncio.Task[None] | None" = None

    def text(self) -> str:
        head = BOARD_EVENT_HEADS.get(self.by, f"{self.by} が書きました")
        revs = f"rev {self.first_rev}" if self.first_rev == self.last_rev else f"rev {self.first_rev}〜{self.last_rev}"
        body = "・".join(s for s in self.summaries if s)
        out = f"{head}: {body}（{revs}）" if body else f"{head}（{revs}）"
        notes = [n for n in self.notes if n]
        return out + (f" メモ: {'・'.join(notes)}" if notes else "")


class ChatLog:
    """Per-document chat log stored under `data_dir/scribe/chats/<doc_id>.jsonl`."""

    def __init__(
        self,
        app: Any,
        *,
        pulse: Pulse,
        clock: Clock,
        rotate_bytes: int = CHAT_FILE_ROTATE,
    ) -> None:
        self._app = app
        self._pulse = pulse
        self._clock = clock
        self._rotate_bytes = rotate_bytes
        self._lock = asyncio.Lock()
        self._open = False
        self._dir: Path | None = None
        self._doc_id = ""
        self._header: ChatHeader | None = None
        self._lines: list[ChatLine] = []
        self._last_seq = 0
        self._size = 0
        self._dirty = False
        self._groups: list[_Group] = []
        self._persist_error: str | None = None
        self._log = app.logger

    @property
    def last_seq(self) -> int:
        return self._last_seq

    @property
    def doc_id(self) -> str:
        return self._doc_id

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def persist_error(self) -> str | None:
        return self._persist_error

    @property
    def file_name(self) -> str:
        return f"{self._doc_id}.jsonl"

    @property
    def path(self) -> str | None:
        return str(self._dir / self.file_name) if self._open and self._dir is not None else None

    async def open(self, *, doc_id: str, name: str, home: Home) -> None:
        if self._open:
            await self.close()
        if not isinstance(doc_id, str) or not _DOC_ID_RE.match(doc_id):
            raise ValueError(f"doc_id must match {_DOC_ID_RE.pattern}: {doc_id!r}")
        chats_dir = Path(self._app.data_dir) / SCRIBE_DIR / "chats"
        fname = f"{doc_id}.jsonl"
        target = chats_dir / fname
        try:
            data = await asyncio.to_thread(_store_read, target)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("chatlog: cannot read %s (%s); refusing to open", target, exc)
            raise ChatLogError("read_failed", f"会話の記録を読めません（{target}）: {exc}") from exc

        header = ChatHeader(doc_id, name, home)
        lines: list[ChatLine] = []
        dirty = data is None
        if data is not None:
            lines, dirty = await self._load(chats_dir, doc_id, header, data, fname)

        self._dir = chats_dir
        self._doc_id = doc_id
        self._header = header
        self._lines = lines
        self._last_seq = max((ln.seq for ln in lines), default=0)
        self._dirty = dirty
        self._size = len(_encode(header.to_json())) + sum(len(_encode(ln.to_json())) for ln in lines)
        self._groups = []
        self._persist_error = None
        self._open = True
        self._log.info("chatlog: opened %s (%d lines, last seq %d)", target, len(lines), self._last_seq)

    async def _load(
        self,
        chats_dir: Path,
        doc_id: str,
        header: ChatHeader,
        data: bytes,
        fname: str,
    ) -> tuple[list[ChatLine], bool]:
        text = data.decode("utf-8-sig", errors="replace")
        raw = [r.strip() for r in text.split("\n") if r.strip()]
        dirty = not text.endswith("\n") and bool(raw)
        bad = 0
        lines: list[ChatLine] = []
        old_header: dict[str, Any] | None = None
        for i, r in enumerate(raw):
            try:
                obj = json.loads(r)
                if not isinstance(obj, dict):
                    raise ValueError("not an object")
                if i == 0 and "format" in obj:
                    old_header = obj
                    continue
                lines.append(ChatLine.from_json(obj))
            except (ValueError, KeyError, TypeError):
                bad += 1

        if old_header is not None:
            fmt = str(old_header.get("format", ""))
            if fmt != CHAT_FORMAT:
                if fmt.startswith(_FORMAT_FAMILY):
                    raise ChatLogError(
                        "unsupported_format",
                        f"会話の記録の形式が新しい（{fmt}）ため開けません。SDK を更新してください",
                    )
                bad += 1
                dirty = True
        else:
            dirty = True

        if bad:
            dirty = True
            await self._backup(chats_dir, doc_id, data, bad)
        else:
            try:
                same = old_header is not None and ChatHeader.from_json(old_header) == header
            except (ValueError, KeyError, TypeError):
                same = False
            if not same:
                dirty = True

        lines.sort(key=lambda ln: ln.seq)
        return lines, dirty

    async def _backup(self, chats_dir: Path, doc_id: str, data: bytes, bad: int) -> None:
        name = f"{doc_id}.broken-{int(self._clock.now())}.jsonl"
        self._log.warning(
            "chatlog: %d unreadable line(s) in %s; keeping backup at %s",
            bad,
            chats_dir / f"{doc_id}.jsonl",
            chats_dir / name,
        )
        try:
            await asyncio.to_thread(_store_write, chats_dir / name, data)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("chatlog: could not write backup: %s", exc)

    async def close(self) -> None:
        if not self._open:
            return
        try:
            await self._commit([])
        finally:
            for g in self._groups:
                self._cancel_timer(g)
            self._groups = []
            self._open = False
            self._lines = []
            self._dir = None

    async def append(self, speaker: Speaker, text: str, **fields: Any) -> ChatLine:
        self._require_open()
        spec = self._spec(speaker, text, fields)
        out = await self._commit([spec])
        return out[-1]

    async def append_many(self, items: Any) -> list[ChatLine]:
        self._require_open()
        specs = [self._spec(sp, tx, dict(rest[0]) if rest else {}) for sp, tx, *rest in items]
        if not specs:
            return []
        return await self._commit(specs)

    async def add_summary(self, upto: int, text: str) -> ChatLine:
        self._require_open()
        if isinstance(upto, bool) or not isinstance(upto, int) or upto < 0:
            raise ValueError(f"upto must be an int >= 0, got {upto!r}")
        out = await self._commit([self._spec("system", text, {"kind": "summary", "upto": upto})], check_upto=upto)
        return out[-1]

    def _require_open(self) -> None:
        if not self._open:
            raise ValueError("chat log is not open (open a document first)")

    def _spec(self, speaker: Any, text: Any, fields: dict[str, Any]) -> dict[str, Any]:
        if speaker not in SPEAKERS:
            raise ValueError(f"speaker must be one of {SPEAKERS}, got {speaker!r}")
        if not isinstance(text, str):
            raise ValueError("text must be a str")
        kind = fields.get("kind")
        if kind is not None and kind not in CHAT_KINDS:
            raise ValueError(f"kind must be one of {CHAT_KINDS} or None, got {kind!r}")
        if "seq" in fields or "at" in fields:
            raise ValueError("seq and at are set by the chat log")
        known: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        for k, v in fields.items():
            if k == "extra":
                extra.update(v or {})
            elif k in _LINE_FIELDS:
                known[k] = v
            else:
                extra[k] = v
        for k in ("materials", "failed", "dropped"):
            if k in known:
                known[k] = tuple(known[k] or ())
        return {"speaker": speaker, "text": text, "extra": extra, **known}

    def note_board_event(self, *, by: Author, summary: str, revision: int, note: str = "") -> None:
        if not self._open:
            return
        now = self._clock.monotonic()
        g = self._groups[-1] if self._groups else None
        if g is None or g.by != by or now - g.first_mono > BOARD_EVENT_WINDOW:
            g = _Group(by=by, first_mono=now, first_at=self._clock.now(), first_rev=revision, last_rev=revision)
            self._groups.append(g)
            self._start_timer(g)
        g.last_rev = revision
        if summary:
            g.summaries.append(summary)
        if note:
            g.notes.append(note)

    async def flush_board_events(self) -> None:
        if self._open:
            await self._commit([])

    def _start_timer(self, g: _Group) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        g.timer = loop.create_task(self._flush_after_window(g))

    async def _flush_after_window(self, g: _Group) -> None:
        await self._clock.sleep(max(0.0, BOARD_EVENT_WINDOW - (self._clock.monotonic() - g.first_mono)))
        try:
            if self._open and g in self._groups:
                await self._commit([], upto_group=g)
        except Exception:  # noqa: BLE001
            self._log.exception("chatlog: flushing board events after window failed")

    @staticmethod
    def _cancel_timer(g: _Group) -> None:
        t, g.timer = g.timer, None
        if t is not None and not t.done() and t is not asyncio.current_task():
            t.cancel()

    def _materialize(self, specs: list[dict[str, Any]], start_seq: int) -> list[ChatLine]:
        out: list[ChatLine] = []
        for i, spec in enumerate(specs):
            sp = dict(spec)
            at = sp.pop("at_epoch", None)
            out.append(ChatLine(seq=start_seq + i, at=iso_at(self._clock.now() if at is None else at), **sp))
        return out

    async def _commit(
        self,
        extra: list[dict[str, Any]],
        *,
        upto_group: _Group | None = None,
        check_upto: int | None = None,
    ) -> list[ChatLine]:
        async with self._lock:
            self._require_open()
            groups = self._groups
            if upto_group is not None:
                if upto_group not in groups:
                    return []
                groups = groups[: groups.index(upto_group) + 1]
            specs = [
                {
                    "speaker": "board",
                    "text": g.text(),
                    "by": g.by,
                    "revision": g.last_rev,
                    "extra": {},
                    "at_epoch": g.first_at,
                }
                for g in groups
            ]
            specs += extra
            if not specs:
                return []
            if check_upto is not None and check_upto > self._last_seq + len(groups):
                raise ValueError(f"upto {check_upto} is beyond the last line ({self._last_seq})")
            for g in groups:
                self._cancel_timer(g)
            self._groups = self._groups[len(groups) :]
            new = self._materialize(specs, self._last_seq + 1)
            batch = sum(len(_encode(ln.to_json())) for ln in new)
            if self._size + batch > self._rotate_bytes and self._lines:
                await self._rotate()
                new = self._materialize(specs, self._last_seq + 1)
                batch = sum(len(_encode(ln.to_json())) for ln in new)
            self._lines.extend(new)
            self._last_seq = new[-1].seq
            self._size += batch
            self._pulse.bump()
            await self._persist(new)
            return new

    async def _persist(self, new: list[ChatLine]) -> None:
        assert self._dir is not None
        target = self._dir / self.file_name
        try:
            if not self._dirty:
                await asyncio.to_thread(_store_append, target, b"".join(_encode(ln.to_json()) for ln in new))
            else:
                await asyncio.to_thread(_store_write, target, self._serialize())
            self._dirty = False
            self._persist_error = None
        except BaseException as exc:
            self._dirty = True
            if isinstance(exc, asyncio.CancelledError):
                raise
            self._persist_error = str(exc) or type(exc).__name__
            self._log.warning("chatlog: could not write %s (%s); lines kept in memory", target, exc)

    def _serialize(self) -> bytes:
        assert self._header is not None
        return _encode(self._header.to_json()) + b"".join(_encode(ln.to_json()) for ln in self._lines)

    async def _rotate(self) -> None:
        assert self._dir is not None and self._header is not None
        try:
            names = await asyncio.to_thread(_store_names, self._dir)
            taken = {
                m.group(1)
                for n in names
                if (m := re.fullmatch(re.escape(self._doc_id) + r"\.(\d+)\.jsonl", n))
            }
            n = 1
            while str(n) in taken:
                n += 1
            archive = f"{self._doc_id}.{n}.jsonl"
            await asyncio.to_thread(_store_write, self._dir / archive, self._serialize())
        except Exception as exc:  # noqa: BLE001
            self._log.warning("chatlog: could not roll %s over (%s)", self._dir / self.file_name, exc)
            return

        summary = next((ln for ln in reversed(self._lines) if ln.kind == "summary"), None)
        seq, at = self._last_seq + 1, iso_at(self._clock.now())
        if summary is not None:
            head = dataclasses.replace(summary, seq=seq, at=at, extra={**summary.extra, "carried": True})
        else:
            head = ChatLine(
                seq=seq,
                at=at,
                speaker="system",
                kind="notice",
                extra={"carried": True},
                text=f"会話の記録が大きくなったため、前の分を {archive} へ回しました",
            )
        self._lines = [head]
        self._last_seq = seq
        self._size = len(_encode(self._header.to_json())) + len(_encode(head.to_json()))
        self._dirty = True

    def lines_since(self, seq: int, limit: int | None = None) -> list[ChatLine]:
        if seq < 0:
            n = READ_CHAT_DEFAULT if limit is None else limit
            return list(self._lines[-n:]) if n > 0 else []
        out = [ln for ln in self._lines if ln.seq > seq]
        return out[:limit] if limit is not None else out
