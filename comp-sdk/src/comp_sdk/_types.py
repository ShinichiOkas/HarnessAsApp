"""Shared types, constants, and hook contracts for comp_sdk.

Pure standard-library module with zero external or host-specific dependencies.
"""
from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

SCRIBE_PROTOCOL = 1
CHAT_FORMAT = "comp-scribe-chat/1"
MANIFEST_FORMAT = "comp-app/1"
CSRF_HEADER = "X-Comp-Token"
CSRF_META_NAME = "comp-csrf-token"

READ_WAIT_MAX = 10.0
LISTEN_WAIT_DEFAULT = 90.0
LISTEN_WAIT_MAX = 300.0
READ_CHANGES_MAX = 50
READ_CHAT_DEFAULT = 20
AUTOSAVE_DEBOUNCE = 0.25
HISTORY_KEEP_REVISIONS = 200
HISTORY_KEEP_DAYS = 30
EXTERNAL_POLL_INTERVAL = 2.0
BOARD_EVENT_WINDOW = 10.0
CHAT_FILE_ROTATE = 5 * 1024 * 1024
SAY_TEXT_MAX = 4_000
NEED_READ_PART = 2_000
UPLOAD_MAX = 20 * 1024 * 1024
AGENT_ACTIVE_S = 20.0
HUMAN_ACTIVE_S = 2.0
DOC_ID_LEN = 12
MAX_TOOLS = 8  # Maximum MCP tools exposed to the host agent

COMMON_MCP_TOOLS: tuple[str, ...] = ("docs", "read", "write", "reply", "listen", "materials")
APP_TOOLS_MAX_WITH_WHITEBOARD = MAX_TOOLS - len(COMMON_MCP_TOOLS)  # 2 app-specific MCP tools (total 8)

SCRIBE_DIR = "scribe"
WILDCARD_KEY = "*"
REPLACE_ACTION = "__replace__"

Caller = Literal["human", "agent"]
CALLERS: tuple[str, ...] = ("human", "agent")

Author = Literal["human", "agent", "external"]
AUTHORS: tuple[str, ...] = ("human", "agent", "external")

Speaker = Literal["human", "agent", "board", "system"]
SPEAKERS: tuple[str, ...] = ("human", "agent", "board", "system")

ScribeLayout = Literal["canvas", "document"]
SCRIBE_LAYOUTS: tuple[str, ...] = ("canvas", "document")

HomeKind = Literal["workspace", "scratchpad"]
HOME_KINDS: tuple[str, ...] = ("workspace", "scratchpad")

MaterialKind = Literal["file", "text", "workspace", "folder", "expertise"]
MATERIAL_KINDS: tuple[str, ...] = ("file", "text", "workspace", "folder", "expertise")

AgentState = Literal["idle", "listening", "thinking", "error"]
AGENT_STATES: tuple[str, ...] = ("idle", "listening", "thinking", "error")

Actor = Literal["human", "agent"]
ACTORS: tuple[str, ...] = ("human", "agent")

ChatKind = Literal["summary", "material", "opened", "cancelled", "error", "notice"]
OPEN_SUMMARY = "文書を開いた"  # summary of the revision recorded when a file is opened
AUTHOR_LABELS: dict[str, str] = {
    "human": "人",
    "agent": "AI",
    "external": "外の書き換え",
}
CHAT_KINDS: tuple[str, ...] = ("summary", "material", "opened", "cancelled", "error", "notice")

ErrorCode = Literal[
    "stale",
    "bad_request",
    "no_doc",
    "queue_full",
    "human_only",
    "agent_only",
    "not_found",
    "exists",
    "readonly",
    "unsupported",
    "too_large",
    "stopped_by_human",
]

DOC_ACTIONS_MCP: tuple[str, ...] = ("list", "open", "new", "history", "revert", "undo", "redo", "open_ui")
DOC_ACTIONS_HUMAN_ONLY: frozenset[str] = frozenset({"rename", "delete", "import", "export_json"})
DOC_ACTIONS_PAGE: tuple[str, ...] = (
    "cancel",
    "stop_agent",
    "resume_agent",
    "busy",
    "idle",
    "select",
    "dismiss",
    "overwrite",
    "accept_external",
    "save_to_scratchpad",
)
DOC_ACTIONS_ALL: tuple[str, ...] = DOC_ACTIONS_MCP + tuple(sorted(DOC_ACTIONS_HUMAN_ONLY)) + DOC_ACTIONS_PAGE

MATERIAL_ACTIONS_MCP: tuple[str, ...] = (
    "list",
    "add_text",
    "add_workspace",
    "read",
    "search",
    "pin",
    "unpin",
    "remove",
)
MATERIAL_ACTIONS_HUMAN_ONLY: frozenset[str] = frozenset({"add_upload", "add_file", "add_folder", "exclude", "include"})
MATERIAL_ACTIONS_ALL: tuple[str, ...] = MATERIAL_ACTIONS_MCP + tuple(sorted(MATERIAL_ACTIONS_HUMAN_ONLY))

NEXT_BY_VALUES: tuple[str, ...] = ("human", "agent", "none")
NEXT_BY_LABELS: Mapping[str, str] = {"human": "ユーザー", "agent": "AI", "none": "なし"}
CHECKPOINT_FIELD_MAX = 400

Doc = Any
Op = dict[str, Any]


class DefinitionError(ValueError):
    """Raised at definition/startup time when an app configuration violates SDK contracts."""


class ToolDefinitionError(DefinitionError):
    """Raised when tool registration violates naming or count rules."""


class ToolRefused(Exception):
    """Raised by a tool to refuse a request cleanly with a user/agent-readable reason."""


@dataclass(frozen=True)
class ToolImage:
    """A picture a tool returns. The AI receives it as an image it can see, the page as a `data_uri`.

    Annotate the tool `-> dict[str, Any] | ToolImage`. `info` is sent along with the picture as JSON.
    """

    data: bytes = field(repr=False)
    mime: str
    info: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {**self.info, "mime": self.mime, "data_uri": f"data:{self.mime};base64,{base64.b64encode(self.data).decode('ascii')}"}


def is_op(obj: Any) -> bool:
    return isinstance(obj, dict) and isinstance(obj.get("action"), str) and bool(obj["action"])


def replace_op() -> Op:
    return {"action": REPLACE_ACTION}


def iso_at(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def parse_at(s: str) -> float:
    return datetime.fromisoformat(s).timestamp()


def new_doc_id() -> str:
    return uuid.uuid4().hex[:DOC_ID_LEN]


def _drop_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def no_doc_message(prefix: str) -> str:
    return (
        f"文書が開いていません。先に {prefix}_docs の open か new で文書を開き（新しい話題なら new で作る）、"
        "その後この呼び出しをもう一度行ってください。"
    )


@dataclass(frozen=True)
class Home:
    kind: HomeKind
    folder: str

    def to_json(self) -> dict[str, str]:
        return {"kind": self.kind, "folder": self.folder}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Home":
        return cls(d["kind"], str(d["folder"]))


@dataclass(frozen=True)
class SaveState:
    ok: bool = True
    revision: int = 0
    at: str | None = None
    error: str | None = None
    hash: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"ok": self.ok, "revision": self.revision, "at": self.at, "error": self.error, "hash": self.hash}


@dataclass(frozen=True)
class BoardSnapshot:
    doc_id: str
    name: str
    path: str | None
    home: Home
    doc: Doc
    revision: int
    updated_by: Author | None = None
    updated_at: str | None = None
    saved: SaveState = field(default_factory=SaveState)
    readonly: bool = False

    def doc_json(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "name": self.name,
            "path": self.path,
            "home": self.home.to_json(),
            "revision": self.revision,
            "saved": self.saved.to_json(),
            "readonly": self.readonly,
        }


@dataclass(frozen=True)
class DocEntry:
    name: str
    path: str
    size: int | None = None
    mtime: float | None = None
    doc_id: str | None = None
    is_open: bool = False
    importable: bool = False
    label: str | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "path": self.path,
            "size": self.size,
            "mtime": self.mtime,
            "doc_id": self.doc_id,
            "open": self.is_open,
        }
        if self.importable:
            out["importable"] = True
        if self.label:
            out["label"] = self.label
        return out


@dataclass(frozen=True)
class HistoryKeep:
    revisions: int = HISTORY_KEEP_REVISIONS
    days: int = HISTORY_KEEP_DAYS


@dataclass(frozen=True)
class OpFailure:
    op: Op
    reason: str

    def to_json(self) -> dict[str, Any]:
        return {"op": self.op, "reason": self.reason}


@dataclass(frozen=True)
class DroppedOp:
    op: Op
    conflicts: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {"op": self.op, "conflicts": list(self.conflicts)}


@dataclass(frozen=True)
class Change:
    revision: int
    by: Author
    at: str
    ops: tuple[Op, ...]
    summary: str
    keys: tuple[str, ...]

    def to_json(self, with_ops: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {
            "revision": self.revision,
            "by": self.by,
            "at": self.at,
            "summary": self.summary,
            "keys": list(self.keys),
        }
        if with_ops:
            d["ops"] = list(self.ops)
        return d

    def brief(self) -> dict[str, Any]:
        return {"revision": self.revision, "by": self.by, "summary": self.summary}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Change":
        return cls(
            int(d["revision"]),
            d["by"],
            str(d["at"]),
            tuple(d.get("ops") or ()),
            str(d.get("summary", "")),
            tuple(d.get("keys") or ()),
        )


@dataclass(frozen=True)
class ApplyResult:
    revision: int
    applied: tuple[Op, ...]
    failures: tuple[OpFailure, ...] = ()
    summary: str = ""
    dropped: tuple[DroppedOp, ...] = ()
    ok: Literal[True] = True

    @property
    def changed(self) -> bool:
        return bool(self.applied)

    def to_json(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ok": True,
            "revision": self.revision,
            "applied": len(self.applied),
            "failures": [f.to_json() for f in self.failures],
            "summary": self.summary,
        }
        if self.dropped:
            d["dropped"] = [x.to_json() for x in self.dropped]
        return d


@dataclass(frozen=True)
class Stale:
    revision: int
    conflicts: tuple[str, ...]
    changes: tuple[Change, ...]
    message: str
    ok: Literal[False] = False
    code: Literal["stale"] = "stale"

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": "stale",
            "revision": self.revision,
            "conflicts": list(self.conflicts),
            "changes": [c.brief() for c in self.changes],
            "message": self.message,
        }


@dataclass(frozen=True)
class Refusal:
    code: ErrorCode
    message: str
    extra: Mapping[str, Any] = field(default_factory=dict)
    ok: Literal[False] = False

    def to_json(self) -> dict[str, Any]:
        d: dict[str, Any] = {"ok": False, "code": self.code, "message": self.message}
        d.update(self.extra)
        return d


WriteOutcome = ApplyResult | Stale | Refusal

_CHAT_KNOWN = (
    "seq",
    "at",
    "speaker",
    "text",
    "kind",
    "by",
    "materials",
    "turn",
    "revision",
    "applied",
    "failed",
    "dropped",
    "upto",
)


@dataclass(frozen=True)
class ChatLine:
    seq: int
    at: str
    speaker: Speaker
    text: str
    kind: ChatKind | None = None
    by: Author | None = None
    materials: tuple[str, ...] = ()
    turn: int | None = None
    revision: int | None = None
    applied: str | None = None
    failed: tuple[dict[str, Any], ...] = ()
    dropped: tuple[dict[str, Any], ...] = ()
    upto: int | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        d: dict[str, Any] = dict(self.extra)
        d.update(
            _drop_none(
                {
                    "seq": self.seq,
                    "at": self.at,
                    "speaker": self.speaker,
                    "text": self.text,
                    "kind": self.kind,
                    "by": self.by,
                    "turn": self.turn,
                    "revision": self.revision,
                    "applied": self.applied,
                    "upto": self.upto,
                }
            )
        )
        if self.materials:
            d["materials"] = list(self.materials)
        if self.failed:
            d["failed"] = list(self.failed)
        if self.dropped:
            d["dropped"] = list(self.dropped)
        return d

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "ChatLine":
        return cls(
            seq=int(d["seq"]),
            at=str(d["at"]),
            speaker=d["speaker"],
            text=str(d.get("text", "")),
            kind=d.get("kind"),
            by=d.get("by"),
            materials=tuple(d.get("materials") or ()),
            turn=d.get("turn"),
            revision=d.get("revision"),
            applied=d.get("applied"),
            failed=tuple(d.get("failed") or ()),
            dropped=tuple(d.get("dropped") or ()),
            upto=d.get("upto"),
            extra={k: v for k, v in d.items() if k not in _CHAT_KNOWN},
        )


@dataclass(frozen=True)
class Checkpoint:
    done: str = ""
    missing: str = ""
    next: str = ""
    next_by: str = ""

    @property
    def given(self) -> bool:
        return bool(self.done or self.missing or self.next or self.next_by)

    def to_json(self) -> dict[str, str]:
        return {"done": self.done, "missing": self.missing, "next": self.next, "next_by": self.next_by}

    def text(self) -> str:
        lines: list[str] = []
        if self.done:
            lines.append(f"**済んだこと**: {self.done[:CHECKPOINT_FIELD_MAX]}")
        if self.missing:
            lines.append(f"**足りないこと**: {self.missing[:CHECKPOINT_FIELD_MAX]}")
        if self.next or self.next_by:
            who = f"（{NEXT_BY_LABELS.get(self.next_by, self.next_by)}）" if self.next_by else ""
            lines.append(f"**次に決めること**{who}: {(self.next or 'なし')[:CHECKPOINT_FIELD_MAX]}")
        return "\n".join(lines)


@dataclass(frozen=True)
class OthersSince:
    changes: tuple[Change, ...] = ()
    said: tuple[ChatLine, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"changes": [c.brief() for c in self.changes], "said": [x.to_json() for x in self.said]}

    def attach(self, result: dict[str, Any]) -> dict[str, Any]:
        out = dict(result)
        out["others_since"] = self.to_json()
        return out


@dataclass(frozen=True)
class Presence:
    active: tuple[Actor, ...] = ()
    agent_stopped: bool = False
    listening: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "active": list(self.active),
            "agent_stopped": self.agent_stopped,
            "listening": self.listening,
        }


@dataclass(frozen=True)
class AgentStatus:
    state: AgentState = "idle"
    turn: int = 0
    queued: int = 0
    listening: bool = False
    progress: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "turn": self.turn,
            "queued": self.queued,
            "listening": self.listening,
            "progress": self.progress,
        }


@dataclass(frozen=True)
class Material:
    id: str
    kind: MaterialKind
    title: str
    source: Mapping[str, str]
    added_by: Caller
    added_at: str
    pinned: bool = False
    size: int | None = None
    note: str | None = None

    def to_json(self) -> dict[str, Any]:
        return _drop_none(
            {
                "id": self.id,
                "kind": self.kind,
                "title": self.title,
                "source": dict(self.source),
                "added_by": self.added_by,
                "added_at": self.added_at,
                "pinned": self.pinned,
                "size": self.size,
                "note": self.note,
            }
        )

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Material":
        return cls(
            str(d["id"]),
            d["kind"],
            str(d.get("title", "")),
            dict(d.get("source") or {}),
            d["added_by"],
            str(d["added_at"]),
            bool(d.get("pinned", False)),
            d.get("size"),
            d.get("note"),
        )


EmptyFn = Callable[[], Doc]
ApplyFn = Callable[[Doc, list[Op]], tuple[Doc, list[Op], list[OpFailure]]]
TouchesFn = Callable[[Doc, Op], set[str] | frozenset[str]]
SniffFn = Callable[[Doc], bool]
LoadFn = Callable[[bytes], Doc]
DumpFn = Callable[[Doc], bytes]
RenderForLLMFn = Callable[[Doc, str], str]
DescribeFn = Callable[[list[Op]], str]
DiffFn = Callable[[Doc, Doc], list[Op]]
RestoreFn = Callable[[Doc, Doc, set[str]], list[Op]]
IdOfFn = Callable[[Doc], str | None]
WithIdFn = Callable[[Doc, str], Doc]


def default_id_of(doc: Doc) -> str | None:
    if isinstance(doc, dict):
        meta = doc.get("metadata")
        if isinstance(meta, dict) and isinstance(meta.get("doc_id"), str) and meta["doc_id"]:
            return meta["doc_id"]
    return None


def default_with_id(doc: Doc, doc_id: str) -> Doc:
    if not isinstance(doc, dict):
        raise TypeError("default with_id requires a dict document")
    meta = doc.get("metadata")
    new_meta = dict(meta) if isinstance(meta, dict) else {}
    new_meta["doc_id"] = doc_id
    out = dict(doc)
    out["metadata"] = new_meta
    return out


def default_load(data: bytes) -> Doc:
    return json.loads(data.decode("utf-8-sig"))


def default_dump(doc: Doc) -> bytes:
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")


def default_touches(doc: Doc, op: Op) -> frozenset[str]:
    return frozenset({WILDCARD_KEY})


def default_describe(ops: Sequence[Op]) -> str:
    counts: dict[str, int] = {}
    for op in ops:
        a = str(op.get("action", "?")) if isinstance(op, dict) else "?"
        counts[a] = counts.get(a, 0) + 1
    return "・".join(f"{a} {n}" for a, n in counts.items())


def _check_callable(name: str, fn: Any, required: bool) -> None:
    if fn is None:
        if required:
            raise DefinitionError(f"{name} is required")
        return
    if not callable(fn):
        raise DefinitionError(f"{name} must be callable, got {type(fn).__name__}")


@dataclass(frozen=True)
class WhiteboardSpec:
    format: str
    suffix: str
    empty: EmptyFn
    apply: ApplyFn
    scratchpad: str = "docs"
    touches: TouchesFn | None = None
    sniff: SniffFn | None = None
    load: LoadFn | None = None
    dump: DumpFn | None = None
    render_for_llm: RenderForLLMFn | None = None
    describe: DescribeFn | None = None
    diff: DiffFn | None = None
    restore: RestoreFn | None = None
    id_of: IdOfFn | None = None
    with_id: WithIdFn | None = None
    history_keep: HistoryKeep | None = None
    importers: dict[str, LoadFn] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.format, str) or not self.format.strip():
            raise DefinitionError("format must be a non-empty string")
        sfx = self.suffix
        if (
            not isinstance(sfx, str)
            or len(sfx) < 2
            or not sfx.startswith(".")
            or any(c in sfx for c in "/\\:*?")
            or sfx.count(".") != 1
        ):
            raise DefinitionError(f"suffix must look like '.json', got {sfx!r}")
        sp = self.scratchpad
        if not isinstance(sp, str) or not sp or sp in (".", "..") or any(c in sp for c in "/\\:") or sp == SCRIBE_DIR:
            raise DefinitionError(f"invalid scratchpad folder name: {sp!r}")
        _check_callable("empty", self.empty, True)
        _check_callable("apply", self.apply, True)
        for name in (
            "touches",
            "sniff",
            "load",
            "dump",
            "render_for_llm",
            "describe",
            "diff",
            "restore",
            "id_of",
            "with_id",
        ):
            _check_callable(name, getattr(self, name), False)
        if (self.id_of is None) != (self.with_id is None):
            raise DefinitionError("id_of and with_id must be given together")
        if self.history_keep is not None and not isinstance(self.history_keep, HistoryKeep):
            raise DefinitionError("history_keep must be a HistoryKeep")

    @property
    def touches_fn(self) -> TouchesFn:
        return self.touches or default_touches

    @property
    def load_fn(self) -> LoadFn:
        return self.load or default_load

    @property
    def dump_fn(self) -> DumpFn:
        return self.dump or default_dump

    @property
    def id_of_fn(self) -> IdOfFn:
        return self.id_of or default_id_of

    @property
    def with_id_fn(self) -> WithIdFn:
        return self.with_id or default_with_id

    @property
    def describe_fn(self) -> DescribeFn:
        return self.describe or default_describe

    @property
    def keep(self) -> HistoryKeep:
        return self.history_keep or HistoryKeep()


@dataclass(frozen=True)
class ExpertiseSpec:
    """Domain expertise exposed to the host MCP agent (replaces internal LLM Scribe)."""

    name: str = "専門家"
    system: str = ""
    ops_doc: str = ""
    knowledge_dir: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise DefinitionError("expertise name must be non-empty")
        if not isinstance(self.system, str) or not isinstance(self.ops_doc, str):
            raise DefinitionError("system and ops_doc must be strings")
        kd = self.knowledge_dir
        if kd is not None and (
            not isinstance(kd, str)
            or not kd.strip()
            or kd.startswith(("/", "\\"))
            or ":" in kd
            or ".." in kd.replace("\\", "/").split("/")
        ):
            raise DefinitionError("knowledge_dir must be a safe relative folder under the app root")

    def guide_sections(self, root: Path) -> list[str]:
        """Guide text for the AI: the role, the ops reference, and every `rules/*.md` in full."""
        parts: list[str] = []
        if self.system.strip():
            parts.append(f"## 専門指針（{self.name}）\n{self.system.strip()}")
        if self.ops_doc.strip():
            parts.append(f"## 盤操作リファレンス（ops）\n{self.ops_doc.strip()}")
        if self.knowledge_dir:
            given = "\n".join(parts)
            texts = [p.read_text(encoding="utf-8-sig").strip() for p in sorted((root / self.knowledge_dir / "rules").glob("*.md"))]
            rules = [t for t in texts if t and t not in given]  # some apps already put a rule in `system`
            if rules:
                parts.append("## ドメインのルール\n" + "\n\n".join(rules))
        return parts
