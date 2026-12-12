"""共有ホワイトボード（盤・会話）とアプリ状態 `Sheet.state` の橋。

処理の正は盤の文書（`board.py`）。`Sheet.state` はバッチ実行・書き戻しコードが読む写しで、
- 盤 → 状態: `sync()`。盤の版（文書の id と revision）が前に写した物と違えば欄を写す。
- 状態 → 盤: `push()`。欄の違いを `set` の op にして当てる。
  イベントループ上からは背景タスクで、ワーカースレッド（同期ツール・`to_thread`）からはループへ渡して待つ。

ブック・シートが替わったとき、書き込み待ちがあれば前のブック・シートに結び付けたまま（`Sheet.bound`）にする。
文書（処理）が替わったとき、実行中でも書き込み待ちでもなければ `Sheet.run` と `Sheet.batch_job` を初期状態に戻す。
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused
from comp_sdk._types import CHAT_KINDS

from . import board as B
from . import xlsx_read

SPEAKERS = ("human", "agent", "board", "system")
PUSH_WAIT_S = 10.0


def whiteboard_of(app: Any) -> Any:
    """`App` から `Whiteboard` インスタンスを取り出す。"""
    return (
        getattr(app, "whiteboard_instance", None)
        or getattr(app, "_wb", None)
        or getattr(app, "_whiteboard", None)
    )


def pulse_bump(s: Any) -> None:
    """GUI の long-polling（`read` / `listen`）をスレッド安全に起床させる。"""
    wb = whiteboard_of(getattr(s, "app", None))
    pulse = getattr(wb, "pulse", None)
    if pulse is None:
        return
    loop = getattr(s, "loop", None)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if loop is not None and running is not loop and loop.is_running():
        loop.call_soon_threadsafe(pulse.bump)
    else:
        pulse.bump()


def idle_run() -> dict[str, Any]:
    """行バッチ処理を実行していないときの進捗状態（`Sheet.run`）。"""
    return {
        "mode": "",
        "running": False,
        "done": 0,
        "total": 0,
        "errors": 0,
        "skipped": 0,
        "started": 0.0,
        "message": "",
        "locked": False,
        "job_id": "",
    }


def sync(s: Any) -> bool:
    """盤 → 状態。写したら True。開いていなければ何もしない。"""
    app = s.app
    try:
        snap = app.board.snapshot()
    except Exception:  # noqa: BLE001 — 盤を持たない構成では何もしない
        return False
    if snap is None:
        return False
    key = (snap.doc_id, snap.revision)
    if key == s.synced:
        return False
    proc = B.process_of(snap.doc)
    switched = s.doc_id is not None and snap.doc_id != s.doc_id
    s.doc_id = snap.doc_id
    if switched:
        if s.run.get("running") or s.pending_writes:
            app.logger.info(
                "process document switched while %s; the run state is kept",
                "running" if s.run.get("running") else "writes pending",
            )
        else:
            if s.run.get("message") or s.run.get("total"):
                app.logger.info(
                    "process document switched; cleared the previous run state (%s)",
                    s.run.get("mode"),
                )
            s.run.clear()
            s.run.update(idle_run())
            s.batch_job = None
    old = (s.state.get("book"), s.state.get("sheet"), int(s.state.get("header_row") or 0))
    s.state.update(proc)
    s.synced = key
    new = (s.state.get("book"), s.state.get("sheet"), int(s.state.get("header_row") or 0))
    if new[:2] != old[:2] or (switched and not new[0]):
        if s.run.get("running") or s.pending_writes:
            app.logger.warning(
                "process switched to %s/%s while %s; pending writes stay bound to %s/%s",
                Path(str(new[0])).name,
                new[1],
                "running" if s.run.get("running") else "writes pending",
                Path(str(old[0])).name,
                old[1],
            )
            if s.bound is None:
                s.bound = (old[0], old[1])
        else:
            s.results.clear()
            s.result_kind.clear()
            s.human_cells.clear()
            s.prev_trial = None
            s.bound = None
            s.batch_job = None
        s.table = None
    elif new[2] != old[2]:
        s.table = None
    return True


def _ops(s: Any) -> tuple[list[dict[str, Any]], int, str | None]:
    snap = s.app.board.snapshot()
    if snap is None:
        return [], 0, None
    want = B.empty()
    want.update({k: s.state.get(k, B.FIELDS[k]) for k in B.FIELDS})
    return B.diff(snap.doc, want), snap.revision, snap.doc_id


async def _apply(s: Any, ops: list[dict[str, Any]], base: int, by: str) -> None:
    r = await s.app.board.apply(ops, base, by=by)
    if not getattr(r, "ok", False):
        s.app.logger.warning(
            "push to board refused (%s): %s",
            getattr(r, "code", type(r).__name__),
            getattr(r, "message", "") or [f.reason for f in getattr(r, "failures", [])],
        )
        s.synced = None
        sync(s)
    else:
        fails = getattr(r, "failures", None) or []
        if fails:
            s.app.logger.warning(
                "push to board: %d op(s) refused: %s",
                len(fails),
                [f.reason for f in fails],
            )


def push(s: Any, by: str = "human") -> None:
    """状態 → 盤（変わった欄だけ）。"""
    try:
        ops, base, doc_id = _ops(s)
    except Exception:  # noqa: BLE001
        return
    if not ops or doc_id is None:
        return
    author = by if by in ("human", "agent", "external") else "human"
    loop = s.loop
    if loop is None:
        s.app.logger.warning("push before start; %d op(s) not sent to the board", len(ops))
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        t = loop.create_task(_apply(s, ops, base, author))
        s._bg.add(t)
        t.add_done_callback(s._bg.discard)
        return
    fut = asyncio.run_coroutine_threadsafe(_apply(s, ops, base, author), loop)
    try:
        fut.result(PUSH_WAIT_S)
    except Exception:  # noqa: BLE001
        s.app.logger.exception("push to board failed")


def chat(s: Any, who: str, text: str, kind: str = "") -> None:
    """共有会話ログへ 1 行追記する。会話が開いていなければログのみ。"""
    wb = whiteboard_of(getattr(s, "app", None))
    log = getattr(wb, "chat", None)
    speaker = who if who in SPEAKERS else "system"
    if kind and kind not in CHAT_KINDS:
        kind = ""
    is_open = getattr(log, "is_open", False)
    is_open = is_open() if callable(is_open) else is_open
    if log is None or not is_open or s.loop is None:
        s.app.logger.info("chat not open; %s: %s", speaker, text[:200])
        return

    async def go() -> None:
        try:
            await log.append(speaker, text, **({"kind": kind} if kind else {}))
        except Exception:  # noqa: BLE001
            s.app.logger.exception("chat append failed")

    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is s.loop:
        t = s.loop.create_task(go())
        s._bg.add(t)
        t.add_done_callback(s._bg.discard)
    else:
        asyncio.run_coroutine_threadsafe(go(), s.loop)


def sheet_reference(book: str, name: str, limit: int = 30000) -> str:
    """同じブックの別シート（資料の `sheet:名`）を TSV 文字列にする。"""
    hr = xlsx_read.guess_header_row(book, name)
    t = xlsx_read.read_table(book, name, header_row=hr)
    cols = [c for c in t.columns if not c.hidden]
    lines = ["\t".join(c.header for c in cols)]
    for row in t.rows:
        if row.hidden:
            continue
        lines.append(
            "\t".join(
                row.values.get(c.letter, "").replace("\n", " ").replace("\t", " ")
                for c in cols
            )
        )
    return "\n".join(lines)[:limit]


class Panels:
    """会話・指示・参考資料の簡易操作口。"""

    def __init__(self, s: Any) -> None:
        self.s = s
        self._lock = threading.Lock()

    def add_chat(self, who: str, text: str, kind: str = "") -> dict[str, Any]:
        chat(self.s, who, text, kind)
        return {"who": who, "text": text, "kind": kind}

    def set_instruction(self, text: str, who: str = "human") -> None:
        self.s.state["instruction"] = text

    def add_material(self, path: str = "", sheet: str = "") -> dict[str, Any]:
        s = self.s
        if sheet:
            ref = f"sheet:{sheet}"
        else:
            p = Path(str(path or "").strip().strip('"'))
            if not str(path or "").strip() or not p.is_file():
                raise ToolRefused(f"ファイルがありません: {path}")
            ref = str(p)
        with self._lock:
            refs = list(s.state.get("refs") or [])
            if ref not in refs:
                refs.append(ref)
            s.state["refs"] = refs
        s.save()
        from . import llm_context

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            llm_context.refresh_refs(s, [ref], str(s.state.get("book") or ""))
        else:
            llm_context.schedule_refresh(s)
        return {"refs": refs}
