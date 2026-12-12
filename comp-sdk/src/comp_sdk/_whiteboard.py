"""Shared whiteboard facade (`Whiteboard`) and the 6 common MCP tools + 1 GUI-only tool."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._board import Board
from ._chatlog import ChatLog
from ._home import HomeKeeper
from ._materials import Materials
from ._ports import SYSTEM_CLOCK, Clock, Pulse
from ._types import (
    AGENT_ACTIVE_S,
    CALLERS,
    DOC_ACTIONS_ALL,
    DOC_ACTIONS_HUMAN_ONLY,
    HUMAN_ACTIVE_S,
    LISTEN_WAIT_DEFAULT,
    LISTEN_WAIT_MAX,
    READ_WAIT_MAX,
    SAY_TEXT_MAX,
    AgentState,
    AgentStatus,
    ApplyResult,
    Caller,
    Change,
    ChatLine,
    Checkpoint,
    Doc,
    ExpertiseSpec,
    Op,
    OthersSince,
    Presence,
    Refusal,
    WhiteboardSpec,
    no_doc_message,
)


@dataclass(frozen=True)
class ToolDef:
    """Internal tool descriptor returned by `tool_defs` and `human_tool_defs`."""

    name: str
    description: str
    fn: Callable[..., Any]
    human_only: bool = False


class Whiteboard:
    """Bundles `Board`, `ChatLog`, `HomeKeeper`, and `Materials` behind the 6+1 whiteboard tools."""

    def __init__(
        self,
        app: Any,
        spec: WhiteboardSpec,
        *,
        expertise: ExpertiseSpec | None = None,
        pulse: Pulse | None = None,
        clock: Clock = SYSTEM_CLOCK,
    ) -> None:
        self._app = app
        self.spec = spec
        self.expertise = expertise
        self.pulse = pulse or Pulse()
        self.clock = clock
        self._log = app.logger

        expertise_dir: Path | None = None
        if expertise is not None and expertise.knowledge_dir:
            expertise_dir = Path(app.root) / expertise.knowledge_dir

        self.board = Board(app, spec, pulse=self.pulse, clock=clock)
        self.chat = ChatLog(app, pulse=self.pulse, clock=clock)
        self.materials = Materials(app, chat=self.chat, pulse=self.pulse, clock=clock, expertise_dir=expertise_dir)
        self.home = HomeKeeper(
            app,
            spec,
            self.board,
            pulse=self.pulse,
            clock=clock,
            chat=self.chat,
            materials=self.materials,
            before_close=self._before_close,
        )

        self._selection: list[str] = []
        self._pending_requests: list[ChatLine] = []
        self._listeners = 0
        self._agent_stopped = False
        self._agent_thinking = False
        self._agent_progress = ""
        self._agent_turn = 0
        self._cancel_gen = 0
        self._guide_sent_to_agent = False
        self._last_active: dict[str, float] = {}
        self._last_seen_rev: dict[str, int] = {}
        self._last_seen_chat: dict[str, int] = {}

        self.board.on_change(self._on_board_change)

    def _prefix(self) -> str:
        m = getattr(self._app, "manifest", None)
        return str(getattr(m, "tool_prefix", "") or "app")

    async def start(self) -> None:
        await self.home.start()

    async def stop(self) -> None:
        self._cancel_gen += 1
        self.pulse.bump()
        await self.home.stop()

    async def _before_close(self) -> None:
        self._selection = []
        self._pending_requests.clear()
        self._agent_thinking = False
        self._agent_progress = ""
        self._last_seen_rev.clear()
        self._last_seen_chat.clear()
        self._cancel_gen += 1
        self.pulse.bump()

    def _on_board_change(self, change: Change) -> None:
        if change.by in CALLERS:
            self._last_active[change.by] = self.clock.monotonic()
        if self.chat.is_open:
            self.chat.note_board_event(by=change.by, summary=change.summary, revision=change.revision)

    async def _ensure_ui(self) -> None:
        fn = getattr(self._app, "ensure_ui", None)
        if callable(fn):
            await fn()

    def _render_for_llm(self, doc: Doc, focus: str = "") -> str:
        if self.spec.render_for_llm is not None:
            try:
                return str(self.spec.render_for_llm(doc, focus))
            except Exception as exc:  # noqa: BLE001
                self._log.warning("whiteboard: render_for_llm failed (%s); falling back to JSON", exc)
        return json.dumps(doc, ensure_ascii=False, indent=2)

    def presence(self) -> Presence:
        now = self.clock.monotonic()
        active: list[str] = []
        if now - self._last_active.get("human", -1e9) <= HUMAN_ACTIVE_S:
            active.append("human")
        if self._agent_thinking or (now - self._last_active.get("agent", -1e9) <= AGENT_ACTIVE_S):
            active.append("agent")
        return Presence(
            active=tuple(active),  # type: ignore[arg-type]
            agent_stopped=self._agent_stopped,
            listening=self._listeners > 0,
        )

    def agent_status(self) -> AgentStatus:
        state: AgentState
        if self._agent_thinking:
            state = "thinking"
        elif self._listeners > 0:
            state = "listening"
        else:
            state = "idle"
        return AgentStatus(
            state=state,
            turn=self._agent_turn,
            queued=len(self._pending_requests),
            listening=self._listeners > 0,
            progress=self._agent_progress,
        )

    def _others_since(self, caller: Caller) -> OthersSince:
        snap = self.board.snapshot()
        prev_rev = self._last_seen_rev.get(caller)
        changes: list[Change] = []
        if snap is not None and prev_rev is not None and snap.revision > prev_rev:
            cs = self.board.changes_since(prev_rev)
            if cs is not None:
                changes = [c for c in cs if c.by != caller]
        prev_seq = self._last_seen_chat.get(caller)
        said: list[ChatLine] = []
        if self.chat.is_open and prev_seq is not None:
            said = [ln for ln in self.chat.lines_since(prev_seq) if ln.speaker not in (caller, "board")]
        if snap is not None:
            self._last_seen_rev[caller] = snap.revision
        if self.chat.is_open:
            self._last_seen_chat[caller] = self.chat.last_seq
        return OthersSince(tuple(changes), tuple(said))

    def full_guide_markdown(self) -> str:
        m = getattr(self._app, "manifest", None)
        label = getattr(m, "label", "Companion App")
        summary = getattr(m, "summary", "")
        p = self._prefix()
        parts: list[str] = [f"# {label} — 操作ガイド"]
        if summary:
            parts.append(summary)
        parts.append(
            f"## 共通ホワイトボードツール（prefix: `{p}`）\n"
            f"- `{p}_docs`: 文書一覧・開く・新規作成・履歴・戻す・UI 表示\n"
            f"- `{p}_read`: 盤の現在状態（`board_view`）・会話・選択要素・未処理チャットを取得\n"
            f"- `{p}_write`: `ops` と `base_revision` で盤を更新（`reply` を添えると会話にも返答）\n"
            f"- `{p}_reply`: 盤を変えずに会話へ返答\n"
            f"- `{p}_listen`: GUI チャットからのユーザー発言を待機（ライブ共同作業モード）\n"
            f"- `{p}_materials`: 参考資料の一覧・追加・閲覧・検索・ピン留め"
        )
        exp = self.expertise
        if exp is not None:
            if exp.system.strip():
                parts.append(f"## 専門指針（{exp.name}）\n{exp.system.strip()}")
            if exp.ops_doc.strip():
                parts.append(f"## 盤操作リファレンス（ops）\n{exp.ops_doc.strip()}")
            if exp.knowledge_dir:
                ref_dir = Path(self._app.root) / exp.knowledge_dir / "reference"
                if ref_dir.is_dir():
                    refs = sorted(f.name for f in ref_dir.glob("*.md") if f.is_file())
                    if refs:
                        items = "\n".join(f"- `{r}`" for r in refs)
                        parts.append(f"## 同梱リファレンス（`{p}_materials` の list / read / search で参照可）\n{items}")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Tool implementations
    # ------------------------------------------------------------------
    async def docs(
        self,
        caller: Caller,
        action: str = "list",
        name: str = "",
        revision: int = -1,
        path: str = "",
        selection: list[str] | None = None,
    ) -> dict[str, Any]:
        if caller not in CALLERS:
            return Refusal("bad_request", f"呼び手が不正です: {caller!r}").to_json()
        if not isinstance(action, str) or action not in DOC_ACTIONS_ALL:
            return Refusal("bad_request", f"未対応の action です: {action!r}").to_json()
        if caller == "agent" and action in DOC_ACTIONS_HUMAN_ONLY:
            return Refusal("human_only", f"{action} は GUI ユーザー専用の操作です。").to_json()

        if action == "list":
            res = await self.home.list_docs()
            if isinstance(res, Refusal):
                return self._others_since(caller).attach(res.to_json())
            return {"ok": True, "home": self.home.home.to_json(), "docs": [d.to_json() for d in res]}

        if action in ("open", "new"):
            snap = await (
                self.home.open_doc(name, by=caller) if action == "open" else self.home.new_doc(name, by=caller)
            )
            if isinstance(snap, Refusal):
                return snap.to_json()
            await self._ensure_ui()
            out: dict[str, Any] = {"ok": True, "doc": snap.doc_json()}
            if caller == "agent":
                out["board_view"] = self._render_for_llm(snap.doc, "")
                if not self._guide_sent_to_agent:
                    self._guide_sent_to_agent = True
                    out["guide"] = self.full_guide_markdown()
            return self._others_since(caller).attach(out)

        if action == "open_ui":
            await self._ensure_ui()
            return {"ok": True, "ui": True, "gui_url": getattr(self._app, "gui_url", None)}

        if action == "history":
            snap = self.board.snapshot()
            if snap is None:
                return Refusal("no_doc", no_doc_message(self._prefix())).to_json()
            if isinstance(revision, int) and not isinstance(revision, bool) and revision >= 1:
                old = self.board.doc_at(revision)
                if old is None:
                    return Refusal("not_found", f"版 {revision} の写しが見つかりません。").to_json()
                return {"ok": True, "view": {"revision": revision, "board": old}}
            return {"ok": True, "history": [c.to_json(with_ops=False) for c in self.board.history()]}

        if action == "revert":
            return (await self.board.revert(revision, by=caller)).to_json()

        if action == "undo":
            return (await self.board.undo(by=caller)).to_json()

        if action == "redo":
            return (await self.board.redo(by=caller)).to_json()

        if action == "rename":
            snap = self.board.snapshot()
            if snap is None:
                return Refusal("no_doc", no_doc_message(self._prefix())).to_json()
            res = await self.home.rename(snap.name, name)
            if isinstance(res, Refusal):
                return self._others_since(caller).attach(res.to_json())
            return {"ok": True, "entry": res.to_json()}

        if action == "delete":
            res = await self.home.delete(name)
            return self._others_since(caller).attach(res.to_json()) if isinstance(res, Refusal) else res

        if action == "import":
            snap = await self.home.import_doc(path, by=caller)
            if isinstance(snap, Refusal):
                return snap.to_json()
            await self._ensure_ui()
            return {"ok": True, "doc": snap.doc_json()}

        if action == "export_json":
            res = await self.home.export_json(path)
            return self._others_since(caller).attach(res.to_json()) if isinstance(res, Refusal) else res

        if action == "select":
            if caller != "human":
                return Refusal("human_only", "select は GUI ユーザー専用の操作です。").to_json()
            if selection is None:
                self._selection = []
            elif isinstance(selection, list):
                self._selection = [str(x) for x in selection if str(x).strip()]
            else:
                return Refusal("bad_request", "selection は文字列の配列で渡してください。").to_json()
            self.pulse.bump()
            return {"ok": True, "selection": list(self._selection)}

        if action == "stop_agent":
            self._agent_stopped = True
            self.pulse.bump()
            return {"ok": True, "agent_stopped": True}

        if action == "resume_agent":
            self._agent_stopped = False
            self.pulse.bump()
            return {"ok": True, "agent_stopped": False}

        if action == "busy":
            self.home.set_busy(True)
            return {"ok": True, "busy": True}

        if action == "idle":
            self.home.set_busy(False)
            return {"ok": True, "busy": False}

        if action == "dismiss":
            self.home.dismiss_notice()
            return {"ok": True}

        if action == "overwrite":
            res = await self.home.overwrite_with_app()
            return self._others_since(caller).attach(res.to_json()) if isinstance(res, Refusal) else res

        if action == "accept_external":
            snap = await self.home.accept_external()
            if isinstance(snap, Refusal):
                return snap.to_json()
            return {"ok": True, "doc": snap.doc_json()}

        if action == "save_to_scratchpad":
            snap = await self.home.save_to_scratchpad()
            if isinstance(snap, Refusal):
                return snap.to_json()
            return {"ok": True, "doc": snap.doc_json()}

        if action == "cancel":
            self._agent_thinking = False
            self._agent_progress = ""
            self._cancel_gen += 1
            self.pulse.bump()
            return {"ok": True, "cancelled": True}

        return Refusal("bad_request", f"未対応の action です: {action!r}").to_json()

    async def read(
        self,
        caller: Caller,
        since_revision: int = -1,
        chat_since: int = -1,
        wait: float = 0.0,
        raw_json: bool = False,
        focus: str = "",
    ) -> dict[str, Any]:
        if caller not in CALLERS:
            return Refusal("bad_request", f"呼び手が不正です: {caller!r}").to_json()

        wait_s = max(0.0, min(float(wait or 0.0), READ_WAIT_MAX))
        if wait_s > 0.0 and not self._has_updates(since_revision, chat_since):
            p0 = self.pulse.count
            await self.pulse.wait(p0, wait_s)
            await self.home.after_wait()

        snap = self.board.snapshot()
        chat_lines = [ln.to_json() for ln in self.chat.lines_since(chat_since)] if self.chat.is_open else []
        notice_obj = self.home.notice
        others = self._others_since(caller)

        out: dict[str, Any] = {
            "ok": True,
            "doc": snap.doc_json() if snap is not None else None,
            "chat": chat_lines,
            "agent": self.agent_status().to_json(),
            "presence": self.presence().to_json(),
            "selection": list(self._selection),
            "pending_requests": [ln.to_json() for ln in self._pending_requests],
            "notice": notice_obj.text if notice_obj is not None else None,
            "others_since": others.to_json(),
        }

        if snap is not None:
            if caller == "human" or raw_json:
                if since_revision < 0:
                    out["board"] = snap.doc
                else:
                    changes = self.board.changes_since(since_revision)
                    if changes is None:
                        out["board"] = snap.doc
                    else:
                        out["changes"] = [c.to_json() for c in changes]
            if caller == "agent":
                out["board_view"] = self._render_for_llm(snap.doc, focus)

        return out

    def _has_updates(self, since_revision: int, chat_since: int) -> bool:
        if since_revision < 0:
            return True
        snap = self.board.snapshot()
        if snap is not None and snap.revision != since_revision:
            return True
        if snap is None and since_revision > 0:
            return True
        if self.chat.is_open and chat_since >= 0 and self.chat.last_seq > chat_since:
            return True
        return False

    async def write(
        self,
        caller: Caller,
        ops: list[Op],
        base_revision: int,
        note: str = "",
        reply: str = "",
        done: str = "",
        missing: str = "",
        next_step: str = "",
        next_by: str = "",
    ) -> dict[str, Any]:
        if caller not in CALLERS:
            return Refusal("bad_request", f"呼び手が不正です: {caller!r}").to_json()
        if caller == "agent" and self._agent_stopped:
            return Refusal(
                "stopped_by_human",
                "GUI ユーザーにより AI の盤編集が停止されています。再開されるまで編集できません。",
            ).to_json()

        self._last_active[caller] = self.clock.monotonic()
        res = await self.board.apply(ops, base_revision, by=caller, note=note)

        if isinstance(res, ApplyResult) and caller == "agent":
            cp = Checkpoint(done=done, missing=missing, next=next_step, next_by=next_by)
            body_parts = [p for p in (reply.strip(), cp.text().strip()) if p]
            if body_parts and self.chat.is_open:
                await self.chat.append(
                    "agent",
                    "\n\n".join(body_parts),
                    revision=res.revision,
                    applied=res.summary or None,
                    failed=[f.to_json() for f in res.failures],
                    dropped=[d.to_json() for d in res.dropped],
                )
            self._pending_requests.clear()
            self._agent_thinking = False
            self._agent_progress = ""
            self._agent_turn += 1
            self.pulse.bump()

        return self._others_since(caller).attach(res.to_json())

    async def reply(
        self,
        caller: Caller,
        message: str,
        done: str = "",
        missing: str = "",
        next_step: str = "",
        next_by: str = "",
    ) -> dict[str, Any]:
        if caller not in CALLERS:
            return Refusal("bad_request", f"呼び手が不正です: {caller!r}").to_json()
        if not self.chat.is_open:
            return Refusal("no_doc", no_doc_message(self._prefix())).to_json()
        cp = Checkpoint(done=done, missing=missing, next=next_step, next_by=next_by)
        body_parts = [p for p in (str(message or "").strip(), cp.text().strip()) if p]
        if not body_parts:
            return Refusal("bad_request", "message が空です。").to_json()
        line = await self.chat.append(caller, "\n\n".join(body_parts))
        if caller == "agent":
            self._pending_requests.clear()
            self._agent_thinking = False
            self._agent_progress = ""
            self._agent_turn += 1
            self.pulse.bump()
        return self._others_since(caller).attach({"ok": True, "seq": line.seq, "at": line.at})

    async def listen(self, caller: Caller, timeout: float = LISTEN_WAIT_DEFAULT) -> dict[str, Any]:
        if caller not in CALLERS:
            return Refusal("bad_request", f"呼び手が不正です: {caller!r}").to_json()
        wait_s = max(0.0, min(float(timeout if timeout is not None else LISTEN_WAIT_DEFAULT), LISTEN_WAIT_MAX))
        deadline = self.clock.monotonic() + wait_s
        start_gen = self._cancel_gen

        self._listeners += 1
        self.pulse.bump()
        try:
            while True:
                if self._pending_requests:
                    reqs = [ln.to_json() for ln in self._pending_requests]
                    self._pending_requests.clear()
                    self._agent_thinking = True
                    self.pulse.bump()
                    snap = self.board.snapshot()
                    return self._others_since(caller).attach(
                        {
                            "ok": True,
                            "event": "human_message",
                            "requests": reqs,
                            "revision": snap.revision if snap is not None else 0,
                            "board_view": self._render_for_llm(snap.doc, "") if snap is not None else "",
                            "selection": list(self._selection),
                        }
                    )
                if self._cancel_gen != start_gen:
                    snap = self.board.snapshot()
                    return self._others_since(caller).attach(
                        {
                            "ok": True,
                            "event": "cancelled",
                            "revision": snap.revision if snap is not None else 0,
                            "selection": list(self._selection),
                        }
                    )
                rem = deadline - self.clock.monotonic()
                if rem <= 0:
                    snap = self.board.snapshot()
                    return self._others_since(caller).attach(
                        {
                            "ok": True,
                            "event": "timeout",
                            "revision": snap.revision if snap is not None else 0,
                            "selection": list(self._selection),
                        }
                    )
                p0 = self.pulse.count
                await self.pulse.wait(p0, rem)
        finally:
            self._listeners = max(0, self._listeners - 1)
            self.pulse.bump()

    async def materials_act(self, caller: Caller, action: str = "list", **kwargs: Any) -> dict[str, Any]:
        return await self.materials.act(caller, action, **kwargs)

    async def say(
        self,
        message: str = "",
        materials: list[str] | None = None,
        text: str = "",
    ) -> dict[str, Any]:
        msg = (message if isinstance(message, str) and message.strip() else text) if isinstance(text, str) else message
        if not isinstance(msg, str) or not msg.strip():
            return Refusal("bad_request", "message が空です。").to_json()
        msg = msg.strip()
        if len(msg) > SAY_TEXT_MAX:
            return Refusal("too_large", f"発言が長すぎます（上限 {SAY_TEXT_MAX} 文字）。").to_json()
        if not self.chat.is_open:
            return Refusal("no_doc", no_doc_message(self._prefix())).to_json()
        mats = [str(x) for x in (materials or []) if str(x).strip()]
        line = await self.chat.append("human", msg, materials=mats)
        self._pending_requests.append(line)
        self.pulse.bump()
        listening = self._listeners > 0
        return {
            "ok": True,
            "seq": line.seq,
            "state": "running" if listening else "queued",
            "listening": listening,
        }

    async def enqueue_request(
        self,
        message: str,
        *,
        speaker: str = "system",
        wake_listener: bool = True,
    ) -> dict[str, Any]:
        """Append a system/app event to chat and optionally wake any active `<prefix>_listen` caller."""
        msg = str(message or "").strip()
        if not msg:
            return {"ok": False, "listening": self._listeners > 0}
        if not self.chat.is_open:
            return {"ok": False, "code": "no_doc", "listening": self._listeners > 0}
        spk = speaker if speaker in ("human", "agent", "system") else "system"
        line = await self.chat.append(spk, msg[:SAY_TEXT_MAX], kind="notice" if spk == "system" else None)
        if wake_listener:
            self._pending_requests.append(line)
        self.pulse.bump()
        return {"ok": True, "seq": line.seq, "listening": self._listeners > 0}


def tool_defs(wb: Whiteboard, prefix: str) -> list[ToolDef]:
    """Return the 6 common MCP tools for `prefix` (exposed to both MCP agent and GUI)."""

    async def _docs(
        action: str = "list",
        name: str = "",
        revision: int = -1,
        path: str = "",
        selection: list[str] | None = None,
        caller: Caller = "agent",
    ) -> dict[str, Any]:
        return await wb.docs(caller, action=action, name=name, revision=revision, path=path, selection=selection)

    async def _read(
        since_revision: int = -1,
        chat_since: int = -1,
        wait: float = 0.0,
        raw_json: bool = False,
        focus: str = "",
        caller: Caller = "agent",
    ) -> dict[str, Any]:
        return await wb.read(
            caller,
            since_revision=since_revision,
            chat_since=chat_since,
            wait=wait,
            raw_json=raw_json,
            focus=focus,
        )

    async def _write(
        ops: list[dict[str, Any]],
        base_revision: int,
        note: str = "",
        reply: str = "",
        done: str = "",
        missing: str = "",
        next_step: str = "",
        next_by: str = "",
        caller: Caller = "agent",
    ) -> dict[str, Any]:
        return await wb.write(
            caller,
            ops=ops,
            base_revision=base_revision,
            note=note,
            reply=reply,
            done=done,
            missing=missing,
            next_step=next_step,
            next_by=next_by,
        )

    async def _reply(
        message: str,
        done: str = "",
        missing: str = "",
        next_step: str = "",
        next_by: str = "",
        caller: Caller = "agent",
    ) -> dict[str, Any]:
        return await wb.reply(
            caller,
            message=message,
            done=done,
            missing=missing,
            next_step=next_step,
            next_by=next_by,
        )

    async def _listen(
        timeout: float = LISTEN_WAIT_DEFAULT,
        caller: Caller = "agent",
    ) -> dict[str, Any]:
        return await wb.listen(caller, timeout=timeout)

    async def _materials(
        action: str = "list",
        material_id: str = "",
        title: str = "",
        text: str = "",
        path: str = "",
        filename: str = "",
        data: str = "",
        query: str = "",
        top_k: int = 10,
        offset: int = 0,
        limit: int = 2000,
        pinned: bool = False,
        file: str = "",
        caller: Caller = "agent",
    ) -> dict[str, Any]:
        return await wb.materials_act(
            caller,
            action=action,
            material_id=material_id or None,
            title=title or None,
            text=text or None,
            path=path or None,
            filename=filename or None,
            data=data or None,
            query=query or None,
            top_k=top_k,
            offset=offset,
            limit=limit,
            pinned=pinned,
            file=file or None,
        )

    return [
        ToolDef(
            f"{prefix}_docs",
            "文書の一覧・開く・新規作成・履歴・戻す・UI表示を行う（action: list/open/new/history/revert/undo/redo/open_ui）。",
            _docs,
        ),
        ToolDef(
            f"{prefix}_read",
            "盤の現在状態（board_view）・会話・選択要素・未処理チャットを取得する。",
            _read,
        ),
        ToolDef(
            f"{prefix}_write",
            "ops と base_revision を渡して盤を更新する。reply を添えると GUI 会話欄にも返答する。",
            _write,
        ),
        ToolDef(
            f"{prefix}_reply",
            "盤を変更せずに GUI 会話欄へ返答する。",
            _reply,
        ),
        ToolDef(
            f"{prefix}_listen",
            "GUI チャット欄からのユーザー発言を最大 timeout 秒待機する（ライブ共同作業モード）。",
            _listen,
        ),
        ToolDef(
            f"{prefix}_materials",
            "参考資料の一覧・テキスト追加・ワークスペース追加・閲覧・検索・ピン留め・削除を行う。",
            _materials,
        ),
    ]


def human_tool_defs(wb: Whiteboard, prefix: str) -> list[ToolDef]:
    """Return the GUI-only tool (`<prefix>_say`) not exposed to the MCP host."""

    async def _say(
        message: str = "",
        materials: list[str] | None = None,
        text: str = "",
    ) -> dict[str, Any]:
        return await wb.say(message=message, materials=materials, text=text)

    return [
        ToolDef(
            f"{prefix}_say",
            "GUI ユーザーが会話欄へ発言を投稿する（GUI 専用）。",
            _say,
            human_only=True,
        )
    ]
