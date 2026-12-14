"""Core whiteboard state, key-level conflict detection, revision history, and undo/redo.

Invariants:
- No `await` occurs between conflict detection -> `spec.apply` -> in-memory commit ->
  `pulse.bump()` -> `on_change` notification.
- History files (`data_dir/scribe/history/<doc_id>/`) are persisted asynchronously in a
  worker thread under `asyncio.shield`, while pending snapshots remain readable in memory
  for `doc_at()`.
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import inspect
import json
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._outside import Doubt, Origin, OutsideMerge, file_bytes, find_origin, leaning, protected
from ._ports import Clock, Pulse
from ._types import (
    AUTHORS,
    AUTHOR_LABELS,
    CALLERS,
    OPEN_SUMMARY,
    READ_CHANGES_MAX,
    REPLACE_ACTION,
    SCRIBE_DIR,
    WILDCARD_KEY,
    ApplyResult,
    Author,
    BoardSnapshot,
    Caller,
    Change,
    Doc,
    DroppedOp,
    Home,
    Op,
    OpFailure,
    Refusal,
    SaveState,
    Stale,
    WhiteboardSpec,
    default_describe,
    is_op,
    iso_at,
    new_doc_id,
    no_doc_message,
    parse_at,
    replace_op,
)

HISTORY_DIR = "history"
INDEX_FILE = "index.jsonl"
META_FILE = "meta.json"
COPY_NOTICE = "この文書は別の文書の写しなので、会話と履歴を分けました"
_DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_ON_CONFLICT = ("refuse", "drop")


def valid_doc_id(doc_id: Any) -> bool:
    """Return True if `doc_id` is safe to use as a history/chat directory or filename."""
    return isinstance(doc_id, str) and bool(_DOC_ID_RE.match(doc_id))


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


@dataclass
class _Open:
    doc_id: str
    name: str
    path: str | None
    home: Home
    doc: Doc
    revision: int
    updated_by: Author | None
    updated_at: str | None
    hist_dir: Path
    index: dict[int, Change] = field(default_factory=dict)
    saved: SaveState = field(default_factory=SaveState)
    readonly: bool = False
    readonly_reason: str = ""
    undo: dict[str, list[int]] = field(default_factory=lambda: {c: [] for c in CALLERS})
    redo: dict[str, list[int]] = field(default_factory=lambda: {c: [] for c in CALLERS})
    pending: dict[int, bytes] = field(default_factory=dict)
    stale_writer: tuple[int, Doc] | None = None  # (origin revision, content) of the last outside file that was behind
    merged: set[int] = field(default_factory=set)  # revisions made by `merge_outside`


class Board:
    """Single active document board with revisioning, key-level conflict checks, and history."""

    def __init__(self, app: Any, spec: WhiteboardSpec, *, pulse: Pulse, clock: Clock) -> None:
        if not isinstance(spec, WhiteboardSpec):
            raise TypeError("spec must be a WhiteboardSpec")
        self._app = app
        self._spec = spec
        self._pulse = pulse
        self._clock = clock
        self._log = app.logger
        self._st: _Open | None = None
        self._listeners: list[Callable[[Change], Any]] = []
        self._hist_lock = asyncio.Lock()
        self._open_lock = asyncio.Lock()
        self._writes: set[asyncio.Task[None]] = set()
        self._bg: set[asyncio.Task[Any]] = set()
        self._open_notice: str | None = None

    @property
    def revision(self) -> int:
        return self._st.revision if self._st is not None else 0

    @property
    def doc_id(self) -> str | None:
        return self._st.doc_id if self._st is not None else None

    @property
    def open_notice(self) -> str | None:
        return self._open_notice

    @property
    def readonly_reason(self) -> str:
        return self._st.readonly_reason if self._st is not None else ""

    def history_dir(self, doc_id: str) -> Path:
        if not valid_doc_id(doc_id):
            raise ValueError(f"bad doc_id: {doc_id!r}")
        return Path(self._app.data_dir) / SCRIBE_DIR / HISTORY_DIR / doc_id

    def snapshot(self) -> BoardSnapshot | None:
        st = self._st
        if st is None:
            return None
        return BoardSnapshot(
            st.doc_id,
            st.name,
            st.path,
            st.home,
            st.doc,
            st.revision,
            st.updated_by,
            st.updated_at,
            st.saved,
            st.readonly,
        )

    def changes_since(self, revision: int) -> list[Change] | None:
        st = self._st
        if st is None or not isinstance(revision, int) or isinstance(revision, bool):
            return None
        if revision < 0 or revision > st.revision:
            return None
        if revision == st.revision:
            return []
        if st.revision - revision > READ_CHANGES_MAX:
            return None
        out: list[Change] = []
        for r in range(revision + 1, st.revision + 1):
            c = st.index.get(r)
            if c is None:
                return None
            if WILDCARD_KEY in c.keys:
                return None
            out.append(c)
        return out

    def history(self, limit: int = 200) -> list[Change]:
        st = self._st
        if st is None or limit <= 0:
            return []
        revs = sorted(st.index, reverse=True)[:limit]
        return [st.index[r] for r in revs]

    def doc_at(self, revision: int) -> Doc | None:
        st = self._st
        if st is None or not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            return None
        if revision == st.revision:
            return copy.deepcopy(st.doc)
        if revision > st.revision:
            return None
        data = st.pending.get(revision)
        if data is None:
            p = st.hist_dir / f"{revision}.json"
            try:
                data = p.read_bytes()
            except OSError:
                return None
        try:
            return self._spec.load_fn(data)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("board: history snapshot %s is unreadable (%s)", revision, exc)
            return None

    async def open(
        self,
        doc: Doc,
        *,
        name: str,
        path: str | None,
        home: Home,
        by: Author,
        before_visible: Callable[[str], Awaitable[None]] | None = None,
    ) -> BoardSnapshot:
        if by not in AUTHORS:
            raise ValueError(f"by must be one of {AUTHORS}, got {by!r}")
        if not isinstance(home, Home):
            raise TypeError("home must be a Home")
        async with self._open_lock:
            await self._drain()
            self._open_notice = None
            spec = self._spec
            doc_id = spec.id_of_fn(doc)
            if doc_id is not None and not valid_doc_id(doc_id):
                self._log.warning("board: document id %r is invalid; assigning a new id", doc_id)
                doc_id = None
            if doc_id is None:
                doc_id = new_doc_id()
                doc = spec.with_id_fn(doc, doc_id)
                self._log.info("board: assigned doc_id %s to %r", doc_id, name)
            elif path is not None and await self._is_newer_copy(doc_id, path):
                old = doc_id
                doc_id = new_doc_id()
                doc = spec.with_id_fn(doc, doc_id)
                self._open_notice = COPY_NOTICE
                self._log.info("board: %r is a copy of doc %s; assigned new doc_id %s", path, old, doc_id)

            hist = self.history_dir(doc_id)
            now = self._clock.now()
            keep = spec.keep
            index, pruned, broken = await asyncio.to_thread(_load_and_prune, hist, keep.revisions, keep.days, now)
            if broken:
                self._log.warning("board: skipped %d unreadable line(s) in %s", broken, hist / INDEX_FILE)
            if pruned:
                self._log.info(
                    "board: pruned %d old revision(s) of doc %s (keep %d revisions or %d days)",
                    pruned,
                    doc_id,
                    keep.revisions,
                    keep.days,
                )

            data = spec.dump_fn(doc)
            last = max(index) if index else 0
            same = last > 0 and await asyncio.to_thread(_same_bytes, hist / f"{last}.json", data)
            at = iso_at(now)
            if same:
                revision = last
                c_last = index[last]
                updated_by, updated_at = c_last.by, c_last.at
            else:
                revision = last + 1
                c = Change(revision, by, at, (replace_op(),), OPEN_SUMMARY, (WILDCARD_KEY,))
                index[revision] = c
                updated_by, updated_at = by, at

            st = _Open(
                doc_id=doc_id,
                name=name,
                path=path,
                home=home,
                doc=doc,
                revision=revision,
                updated_by=updated_by,
                updated_at=updated_at,
                hist_dir=hist,
                index=index,
            )
            if not same:
                st.pending[revision] = data
            if before_visible is not None:
                await before_visible(doc_id)
            self._st = st
            self._pulse.bump()
            if not same:
                await self._write_version(st, index[revision], data, "")
            await asyncio.to_thread(
                _write_meta,
                hist,
                {
                    "doc_id": doc_id,
                    "name": name,
                    "path": path,
                    "home": home.to_json(),
                    "format": spec.format,
                },
                self._log,
            )
            return self.snapshot()  # type: ignore[return-value]

    async def close(self) -> None:
        async with self._open_lock:
            await self._drain()
            if self._st is not None:
                self._st = None
                self._pulse.bump()

    def set_location(self, *, name: str | None = None, path: str | None = None) -> None:
        st = self._st
        if st is None:
            return
        if name is not None:
            st.name = name
        if path is not None:
            st.path = path
        meta = {
            "doc_id": st.doc_id,
            "name": st.name,
            "path": st.path,
            "home": st.home.to_json(),
            "format": self._spec.format,
        }
        _write_meta(st.hist_dir, meta, self._log)
        self._pulse.bump()

    async def apply(
        self,
        ops: Sequence[Op],
        base_revision: int,
        *,
        by: Author,
        note: str = "",
        on_conflict: str = "refuse",
    ) -> ApplyResult | Stale | Refusal:
        _check_by(by, AUTHORS)
        if on_conflict not in _ON_CONFLICT:
            raise ValueError(f"on_conflict must be one of {_ON_CONFLICT}, got {on_conflict!r}")
        pre = self._precheck(base_revision)
        if pre is not None:
            return pre
        if isinstance(ops, (str, bytes, dict)) or not isinstance(ops, Sequence):
            return Refusal("bad_request", "ops は op の並びで渡してください。")
        ops_list = list(ops)
        for i, op in enumerate(ops_list):
            if not is_op(op):
                return Refusal("bad_request", f"ops[{i}] が op の形ではありません（action を持つ dict）。")
            if op["action"] == REPLACE_ACTION:
                return Refusal("bad_request", f"{REPLACE_ACTION} は SDK だけが使う op です（戻すは _docs の revert）。")
        return await self._settle(
            self._commit_ops(ops_list, base_revision, by=by, note=note, on_conflict=on_conflict, kind="write")
        )

    async def merge_outside(self, outside: Doc, latest: int, *, by: Author, note: str = "") -> OutsideMerge:
        """Merge a file somebody wrote outside the app. `latest` is the newest revision they can have read.

        The file is compared with the revision it was written from, so changes by others that its writer did
        not know about survive. See `_outside`.
        """
        st = self._st
        if st is None:
            raise RuntimeError("no document is open")
        origin, base = await asyncio.to_thread(self._outside_base, st, outside, latest, by)
        if self._st is not st:
            return OutsideMerge(latest, Refusal("no_doc", "取り込みの途中で別の文書が開かれました。"))
        ops = None
        if self._spec.diff is not None and base is not None:
            try:
                ops = self._spec.diff(base, outside)
            except Exception as exc:  # noqa: BLE001
                self._log.warning("board: diff with the outside file of %r failed (%s)", st.name, exc)
        if ops is None:
            return OutsideMerge(origin.revision, None, origin.unseen, tuple(d.change for d in origin.doubts if not d.known))
        blocked: list[DroppedOp] = []
        if origin.unseen:  # known to be behind, so a doubtful change by somebody else wins over the file
            for op in list(ops):
                keys = self._keys_of(base, op)
                if any(d.touched_by(keys) and not d.known for d in origin.doubts):
                    ops.remove(op)
                    blocked.append(DroppedOp(op, tuple(sorted(keys))))
        result = await self.apply(ops, origin.revision, by=by, note=note, on_conflict="drop")
        if isinstance(result, ApplyResult) and blocked:
            result = dataclasses.replace(result, dropped=(*result.dropped, *blocked))
        if getattr(result, "applied", ()):
            st.merged.add(result.revision)
        st.stale_writer = (origin.revision, outside) if origin.unseen else None
        done = [self._keys_of(base, op) for op in getattr(result, "applied", ())]
        overwritten = tuple(d.change for d in origin.doubts if any(d.touched_by(k) for k in done))
        return OutsideMerge(origin.revision, result, origin.unseen, overwritten)

    def _outside_base(self, st: _Open, outside: Doc, latest: int, by: Author) -> tuple[Origin, Doc | None]:
        """The revision the file came from and its content. Runs off the event loop."""
        spec = self._spec
        try:
            origin = find_origin(spec, outside, latest, st.index, self.doc_at, by=by, path=st.path, merged=st.merged)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("board: cannot tell what the outside file of %r was written from (%s)", st.name, exc)
            everything = frozenset({WILDCARD_KEY})
            doubtful = tuple(Doubt(c, everything) for r, c in sorted(st.index.items()) if r <= latest and protected(c, by))
            return Origin(latest, (), doubtful), self.doc_at(latest)
        base = self.doc_at(origin.revision)
        if origin.unseen and st.stale_writer is not None and st.stale_writer[0] == origin.revision:
            # The same writer again, still on their own copy: go on from what they wrote last time.
            last = st.stale_writer[1]
            layer = getattr(spec.dump_fn, "file_layer", None)
            if layer is not None:  # give its paragraphs the ids they got on the board
                last = layer.from_file(file_bytes(spec, last, st.path), layer.to_file(st.doc)[1], (), path=st.path)[0]
            if base is None or leaning(spec, base, last, outside, st.path) >= 0:
                base = last
        return origin, base

    async def replace(
        self,
        doc: Doc,
        base_revision: int,
        *,
        by: Author,
        note: str = "",
        summary: str | None = None,
        on_conflict: str = "refuse",
    ) -> ApplyResult | Stale | Refusal:
        _check_by(by, AUTHORS)
        if on_conflict not in _ON_CONFLICT:
            raise ValueError(f"on_conflict must be one of {_ON_CONFLICT}, got {on_conflict!r}")
        pre = self._precheck(base_revision)
        if pre is not None:
            return pre
        return await self._settle(
            self._commit_replace(
                doc,
                base_revision,
                by=by,
                note=note,
                summary=summary,
                on_conflict=on_conflict,
                kind="write",
            )
        )

    async def revert(self, revision: int, *, by: Author) -> ApplyResult | Stale | Refusal:
        _check_by(by, AUTHORS)
        pre = self._precheck(None)
        if pre is not None:
            return pre
        st = self._st
        assert st is not None
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1 or revision > st.revision:
            return Refusal("not_found", f"版 {revision} はありません（いまは rev {st.revision}）。")
        old = self.doc_at(revision)
        if old is None:
            return Refusal("not_found", f"版 {revision} の写しは保持の外です。")
        return await self._settle(
            self._commit_replace(
                old,
                st.revision,
                by=by,
                note="",
                summary=f"rev {revision} に戻した",
                on_conflict="refuse",
                kind="write",
            )
        )

    async def undo(self, *, by: Caller) -> ApplyResult | Stale | Refusal:
        _check_by(by, CALLERS)
        pre = self._precheck(None)
        if pre is not None:
            return pre
        st = self._st
        assert st is not None
        stack = st.undo[by]
        if not stack:
            return Refusal("not_found", "取り消せる変更がありません。")
        r = stack[-1]
        res = self._restore_to(r, r - 1, by=by, summary_prefix="取り消し", kind="undo")
        if isinstance(res, ApplyResult) and not res.failures:
            stack.pop()
            if res.changed:
                st.redo[by].append(res.revision)
        return await self._settle(res)

    async def redo(self, *, by: Caller) -> ApplyResult | Stale | Refusal:
        _check_by(by, CALLERS)
        pre = self._precheck(None)
        if pre is not None:
            return pre
        st = self._st
        assert st is not None
        stack = st.redo[by]
        if not stack:
            return Refusal("not_found", "やり直せる取り消しがありません。")
        u = stack[-1]
        res = self._restore_to(u, u - 1, by=by, summary_prefix="やり直し", kind="redo")
        if isinstance(res, ApplyResult) and not res.failures:
            stack.pop()
            if res.changed:
                st.undo[by].append(res.revision)
        return await self._settle(res)

    def set_saved(self, saved: SaveState) -> None:
        if not isinstance(saved, SaveState):
            raise TypeError("saved must be a SaveState")
        st = self._st
        if st is None:
            return
        st.saved = saved
        self._pulse.bump()

    def set_readonly(self, readonly: bool, reason: str = "") -> None:
        st = self._st
        if st is None:
            return
        ro = bool(readonly)
        if st.readonly == ro and st.readonly_reason == (reason if ro else ""):
            return
        st.readonly = ro
        st.readonly_reason = reason if ro else ""
        self._log.info("board: readonly=%s%s", ro, f" ({reason})" if reason else "")
        self._pulse.bump()

    def on_change(self, fn: Callable[[Change], Any]) -> Callable[[Change], Any]:
        if not callable(fn):
            raise TypeError("on_change requires a callable")
        self._listeners.append(fn)
        return fn

    async def drain(self) -> None:
        await self._drain()

    # ------------------------------------------------------------------
    # Synchronous atomic core (no `await` below until `_write_version`)
    # ------------------------------------------------------------------
    def _precheck(self, base_revision: int | None) -> Refusal | None:
        st = self._st
        if st is None:
            return Refusal("no_doc", no_doc_message(self._prefix()))
        if st.readonly:
            why = f"（{st.readonly_reason}）" if st.readonly_reason else ""
            return Refusal("readonly", f"文書は読み取りだけです{why}。")
        if base_revision is None:
            return None
        if not isinstance(base_revision, int) or isinstance(base_revision, bool):
            return Refusal("bad_request", "base_revision は整数で渡してください。")
        if base_revision < 0 or base_revision > st.revision:
            return Refusal(
                "bad_request",
                f"base_revision {base_revision} は使えません（いまは rev {st.revision}。未来や負の版は無い）。",
            )
        return None

    def _prefix(self) -> str:
        m = getattr(self._app, "manifest", None)
        return str(getattr(m, "tool_prefix", "") or "app")

    def _keys_of(self, doc: Doc, op: Op) -> frozenset[str]:
        keys = self._spec.touches_fn(doc, op)
        if isinstance(keys, (str, bytes)) or not all(isinstance(k, str) for k in keys):
            raise TypeError(f"touches must return a set of str, got {keys!r}")
        return frozenset(keys)

    def _changed_after(self, base: int, exclude_by: str | None) -> tuple[set[str], bool, list[Change]]:
        st = self._st
        assert st is not None
        keys: set[str] = set()
        wild = False
        after: list[Change] = []
        for r in range(base + 1, st.revision + 1):
            c = st.index.get(r)
            if c is None:
                wild = True
                continue
            after.append(c)
            if exclude_by is not None and c.by == exclude_by:
                continue
            if WILDCARD_KEY in c.keys:
                wild = True
            keys.update(c.keys)
        return keys, wild, after

    @staticmethod
    def _op_conflicts(op_keys: frozenset[str], changed: set[str], wild: bool) -> tuple[str, ...]:
        if not op_keys:
            return ()
        if wild:
            return tuple(sorted(op_keys))
        if WILDCARD_KEY in op_keys:
            return tuple(sorted(changed))
        return tuple(sorted(op_keys & changed))

    def _stale(self, base: int, conflicts: set[str], after: list[Change]) -> Stale:
        st = self._st
        assert st is not None
        hit = [c for c in after if WILDCARD_KEY in c.keys or set(c.keys) & conflicts] or after
        who = "・".join(dict.fromkeys(AUTHOR_LABELS.get(c.by, c.by) for c in hit)) or "誰か"
        keys = "・".join(sorted(conflicts))
        msg = (
            f"あなたが見た版（rev {base}）の後に、{who}が {keys} を変えました。"
            f"最新（rev {st.revision}）を読み直してから当ててください。"
        )
        return Stale(st.revision, tuple(sorted(conflicts)), tuple(after), msg)

    def _commit_ops(
        self,
        ops: list[Op],
        base: int,
        *,
        by: str,
        note: str,
        on_conflict: str,
        kind: str,
        summary_prefix: str = "",
    ) -> ApplyResult | Stale:
        st = self._st
        assert st is not None
        cur = st.doc
        op_keys = [self._keys_of(cur, op) for op in ops]
        dropped: list[DroppedOp] = []
        if base < st.revision and ops:
            changed, wild, after = self._changed_after(base, by if on_conflict == "drop" else None)
            per_op = [self._op_conflicts(k, changed, wild) for k in op_keys]
            if any(per_op):
                if on_conflict == "refuse":
                    return self._stale(base, {k for c in per_op for k in c}, after)
                keep_ops: list[Op] = []
                for op, c in zip(ops, per_op):
                    if c:
                        dropped.append(DroppedOp(op, c))
                    else:
                        keep_ops.append(op)
                ops = keep_ops
        if not ops:
            return ApplyResult(st.revision, (), (), "", tuple(dropped))
        out = self._spec.apply(copy.deepcopy(cur), copy.deepcopy(ops))
        new_doc, applied, failures = _check_apply_result(out)
        if not applied:
            return ApplyResult(st.revision, (), failures, "", tuple(dropped))
        keys: set[str] = set()
        for op in applied:
            keys |= self._keys_of(cur, op)
        describe = self._spec.describe or default_describe
        summary = describe(list(applied))
        if summary_prefix:
            summary = f"{summary_prefix}: {summary}" if summary else summary_prefix
        c = self._commit(new_doc, applied, keys, by=by, summary=summary, note=note, kind=kind)
        return ApplyResult(c.revision, applied, failures, summary, tuple(dropped))

    def _commit_replace(
        self,
        doc: Doc,
        base: int,
        *,
        by: str,
        note: str,
        summary: str | None,
        on_conflict: str,
        kind: str,
    ) -> ApplyResult | Stale:
        st = self._st
        assert st is not None
        op = replace_op()
        if base < st.revision:
            changed, wild, after = self._changed_after(base, by if on_conflict == "drop" else None)
            c = self._op_conflicts(frozenset({WILDCARD_KEY}), changed, wild)
            if c:
                if on_conflict == "refuse":
                    return self._stale(base, set(c), after)
                return ApplyResult(st.revision, (), (), "", (DroppedOp(op, c),))
        spec = self._spec
        if spec.id_of_fn(doc) != st.doc_id:
            doc = spec.with_id_fn(doc, st.doc_id)
        s = summary or "丸ごと置き換え"
        ch = self._commit(doc, (op,), {WILDCARD_KEY}, by=by, summary=s, note=note, kind=kind)
        return ApplyResult(ch.revision, (op,), (), s)

    def _restore_to(
        self,
        r: int,
        prev: int,
        *,
        by: str,
        summary_prefix: str,
        kind: str,
    ) -> ApplyResult | Stale | Refusal:
        st = self._st
        assert st is not None
        c = st.index.get(r)
        prev_doc = self.doc_at(prev) if prev >= 1 else None
        if c is None or prev_doc is None:
            return Refusal("not_found", f"rev {r} の前の写しが保持の外なので戻せません。")
        restore = self._spec.restore
        if restore is None or WILDCARD_KEY in c.keys:
            return self._commit_replace(
                prev_doc,
                r,
                by=by,
                note="",
                summary=f"{summary_prefix}（rev {r}）",
                on_conflict="refuse",
                kind=kind,
            )
        ops = restore(copy.deepcopy(st.doc), prev_doc, set(c.keys))
        if not isinstance(ops, list) or not all(is_op(o) for o in ops):
            raise TypeError(f"restore must return a list of ops, got {ops!r}")
        if not ops:
            return ApplyResult(st.revision, ())
        return self._commit_ops(
            ops,
            r,
            by=by,
            note="",
            on_conflict="refuse",
            kind=kind,
            summary_prefix=f"{summary_prefix}（rev {r}）",
        )

    def _commit(
        self,
        new_doc: Doc,
        applied: Sequence[Op],
        keys: set[str],
        *,
        by: str,
        summary: str,
        note: str,
        kind: str,
    ) -> Change:
        st = self._st
        assert st is not None
        rev = st.revision + 1
        at = iso_at(self._clock.now())
        c = Change(rev, by, at, tuple(applied), summary, tuple(sorted(keys)))  # type: ignore[arg-type]
        st.doc = new_doc
        st.revision = rev
        st.updated_by = by  # type: ignore[assignment]
        st.updated_at = at
        st.index[rev] = c
        if kind == "write":
            if by in st.undo:
                st.undo[by].append(rev)
            for s in st.redo.values():
                s.clear()
        self._pulse.bump()
        self._start_write(st, c, note)
        self._notify(c)
        return c

    def _start_write(self, st: _Open, c: Change, note: str) -> None:
        try:
            data = self._spec.dump_fn(st.doc)
        except Exception as exc:  # noqa: BLE001
            self._log.warning("board: dump failed for rev %s (%s); history has no snapshot", c.revision, exc)
            data = None
        if data is not None:
            st.pending[c.revision] = data
        t = asyncio.ensure_future(self._write_version(st, c, data, note))
        self._writes.add(t)
        t.add_done_callback(self._writes.discard)

    async def _write_version(self, st: _Open, c: Change, data: bytes | None, note: str) -> None:
        line = c.to_json()
        if note:
            line["note"] = note
        async with self._hist_lock:
            try:
                await asyncio.to_thread(_write_version_files, st.hist_dir, c.revision, data, line)
            except OSError as exc:
                self._log.warning(
                    "board: could not write history rev %s of doc %s (%s); keeping in memory",
                    c.revision,
                    st.doc_id,
                    exc,
                )
            finally:
                st.pending.pop(c.revision, None)

    async def _settle(self, result: Any) -> Any:
        if self._writes:
            await asyncio.shield(asyncio.gather(*list(self._writes), return_exceptions=True))
        return result

    async def _drain(self) -> None:
        while self._writes:
            await asyncio.gather(*list(self._writes), return_exceptions=True)
            await asyncio.sleep(0)

    def _notify(self, c: Change) -> None:
        for fn in list(self._listeners):
            try:
                r = fn(c)
                if inspect.isawaitable(r):
                    self._spawn(r)
            except Exception:  # noqa: BLE001
                self._log.exception("board: on_change listener failed for rev %s", c.revision)

    def _spawn(self, aw: Any) -> None:
        t = asyncio.ensure_future(aw)
        self._bg.add(t)

        def done(task: asyncio.Task[Any]) -> None:
            self._bg.discard(task)
            if not task.cancelled() and task.exception() is not None:
                self._log.warning("board: background task failed: %s", task.exception())

        t.add_done_callback(done)

    async def _is_newer_copy(self, doc_id: str, path: str) -> bool:
        meta = await asyncio.to_thread(_read_meta, self.history_dir(doc_id))
        old = meta.get("path") if isinstance(meta, dict) else None
        if not isinstance(old, str) or not old or _norm(old) == _norm(path):
            return False
        old_m = await asyncio.to_thread(_file_mtime, old)
        if old_m is False:
            return False
        if old_m is None:
            self._log.info("board: doc %s moved from %r to %r (renamed); keeping id", doc_id, old, path)
            return False
        new_m = await asyncio.to_thread(_file_mtime, path)
        if not isinstance(new_m, float):
            return False
        return new_m >= old_m


def _file_mtime(path: str) -> float | None | bool:
    try:
        return float(Path(path).stat().st_mtime)
    except FileNotFoundError:
        return None
    except OSError:
        return False


def _check_by(by: Any, allowed: tuple[str, ...]) -> None:
    if by not in allowed:
        raise ValueError(f"by must be one of {allowed}, got {by!r}")


def _check_apply_result(out: Any) -> tuple[Doc, tuple[Op, ...], tuple[OpFailure, ...]]:
    if not isinstance(out, tuple) or len(out) != 3:
        raise TypeError("apply must return (new_doc, applied_ops, failures)")
    new_doc, applied, failures = out
    if not isinstance(applied, (list, tuple)) or not all(is_op(o) for o in applied):
        raise TypeError("apply: applied_ops must be a list of ops")
    fl: list[OpFailure] = []
    for f in failures or ():
        if isinstance(f, OpFailure):
            fl.append(f)
        elif isinstance(f, dict) and "op" in f:
            fl.append(OpFailure(f["op"], str(f.get("reason", ""))))
        else:
            raise TypeError("apply: failures must be OpFailure items")
    return new_doc, tuple(applied), tuple(fl)


def _load_and_prune(hist: Path, keep_revisions: int, keep_days: int, now: float) -> tuple[dict[int, Change], int, int]:
    idx = hist / INDEX_FILE
    if not idx.is_file():
        return {}, 0, 0
    changes: dict[int, Change] = {}
    lines: dict[int, str] = {}
    broken = 0
    for raw in idx.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            c = Change.from_json(json.loads(raw))
        except (ValueError, KeyError, TypeError):
            broken += 1
            continue
        changes[c.revision] = c
        lines[c.revision] = raw
    revs = sorted(changes)
    recent = set(revs[-keep_revisions:]) if keep_revisions > 0 else set()
    limit = now - keep_days * 86400
    keep: set[int] = set(recent)
    for r in revs:
        try:
            if parse_at(changes[r].at) >= limit:
                keep.add(r)
        except ValueError:
            keep.add(r)
    gone = [r for r in revs if r not in keep]
    if gone or broken:
        for r in gone:
            try:
                (hist / f"{r}.json").unlink(missing_ok=True)
            except OSError:
                pass
        tmp = idx.with_name(INDEX_FILE + ".tmp")
        tmp.write_text("".join(lines[r] + "\n" for r in sorted(keep)), encoding="utf-8")
        os.replace(tmp, idx)
    return {r: changes[r] for r in sorted(keep)}, len(gone), broken


def _same_bytes(p: Path, data: bytes) -> bool:
    try:
        return p.read_bytes() == data
    except OSError:
        return False


def _write_version_files(hist: Path, revision: int, data: bytes | None, line: dict[str, Any]) -> None:
    hist.mkdir(parents=True, exist_ok=True)
    if data is not None:
        p = hist / f"{revision}.json"
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)
    with open(hist / INDEX_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def _read_meta(hist: Path) -> dict[str, Any]:
    try:
        d = json.loads((hist / META_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(hist: Path, meta: dict[str, Any], log: Any) -> None:
    try:
        hist.mkdir(parents=True, exist_ok=True)
        p = hist / META_FILE
        tmp = p.with_name(META_FILE + ".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as exc:
        log.warning("board: could not write %s (%s)", hist / META_FILE, exc)
