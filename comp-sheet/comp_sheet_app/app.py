"""comp-sheet の本体: 共有ホワイトボード（盤＝処理・会話・資料・履歴・保存）と
GUI 専用操作（`@app.human_tool`）、およびホスト AI チャンク行バッチ処理の束ね。

順序: `app.gui(..., open_on_start=False)` → `app.whiteboard(...)` → `app.expertise(...)`
→ `tools.register_tools(app, s)`（MCP 公開 2 本）→ GUI 専用 `@app.human_tool` 群。
MCP 公開ツールは厳密に 8 本（共通 6 本 ＋ 固有 2 本）。
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from comp_sdk import App, ToolRefused

from . import board as B
from . import (
    batch,
    columns,
    csv_io,
    llm_context,
    new_book,
    paste,
    persist,
    shell_bridge,
    tools,
    xlsx_read,
)
from .expertise import EXPERTISE_KWARGS
from .xlsx_write import BookLocked, is_locked, write_cells

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent

DEFAULT_STATE: dict[str, Any] = {"format": "comp-sheet-state/1", **B.FIELDS, "human_cells": []}
FIRST_PROCESS = "処理"


class Sheet:
    """アプリの状態（1 プロセス 1 つ）。"""

    def __init__(self, app: App) -> None:
        self.app = app
        self.state: dict[str, Any] = dict(DEFAULT_STATE)
        self.table: dict[str, Any] | None = None
        self.results: dict[str, dict[str, str]] = {}
        self.result_kind: dict[str, str] = {}
        self.human_cells: set[str] = set()
        self.run: dict[str, Any] = shell_bridge.idle_run()
        self.pending_writes: dict[str, str] = {}
        self.batch_job: batch.BatchJob | None = None
        self.write_lock = threading.Lock()
        self.listeners: list[Any] = []
        self.synced: tuple[str, int] | None = None
        self.doc_id: str | None = None
        self.bound: tuple[str, str] | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._bg: set[Any] = set()
        self.panels = shell_bridge.Panels(self)
        self.prev_trial: dict[str, Any] | None = None
        self.table_rev: int = 0
        self.csv_source: dict[str, str] | None = None

    def sync(self) -> bool:
        return shell_bridge.sync(self)

    def emit(self, kind: str, **info: Any) -> None:
        """出来事（saved・run_finished・cell_edited）を購読者へ通知する。"""
        for fn in list(self.listeners):
            try:
                fn(kind, **info)
            except Exception:  # noqa: BLE001
                self.app.logger.exception("listener failed for %s", kind)

    @property
    def state_path(self) -> Path:
        return self.app.data_dir / "state.json"

    def load(self) -> None:
        try:
            got = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(got, dict):
                self.state.update({k: v for k, v in got.items() if k in DEFAULT_STATE})
                self.human_cells = set(self.state.get("human_cells") or [])
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001
            self.app.logger.exception("state.json を読めません（既定で始めます）")

    def save(self) -> None:
        """人が直したセルの控えを残し、処理の欄を盤へ写す（盤が正）。"""
        self.state["human_cells"] = sorted(self.human_cells)
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(
                json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        except OSError:
            self.app.logger.exception("state.json を書けません")
        shell_bridge.push(self)


async def _open_first_process(app: App) -> None:
    """初回起動時に住み家へ最初の処理「処理」を作るか開く。"""
    home = app.home
    if home is None:
        app.logger.warning("no home keeper; the first process is not opened")
        return
    # ワークスペースに既存文書がある場合は一覧のままにする。スクラッチパッドか空のときだけ自動オープン
    try:
        docs = await home.list_docs()
        if home.home.kind == "workspace" and isinstance(docs, list) and len(docs) > 0:
            return
    except Exception:  # noqa: BLE001
        pass
    r = await home.new_doc(FIRST_PROCESS, by="human")
    if getattr(r, "ok", True) is False:
        r = await home.open_doc(FIRST_PROCESS, by="human")
    if getattr(r, "ok", True) is False:
        app.logger.warning("cannot open the first process: %s", getattr(r, "message", r))
    else:
        app.logger.info("opened the process %r", FIRST_PROCESS)


def _snapshot(s: Sheet) -> dict[str, Any]:
    return {
        "state": s.state,
        "run": dict(s.run),
        "results": s.results,
        "result_kind": s.result_kind,
        "human_cells": sorted(s.human_cells),
        "pending": len(s.pending_writes),
        "table_rev": getattr(s, "table_rev", 0),
    }


def _read_table(s: Sheet) -> dict[str, Any]:
    """`xlsx_read.read_table` で読み、GUI 頁の形（max_col・rows・hidden_cols）にする。"""
    s.sync()
    st = s.state
    if not st["book"]:
        return _blank_table(s)
    if not st["sheet"]:
        raise ToolRefused("ブックとシートを選んでください")
    try:
        if not st.get("header_row"):
            st["header_row"] = xlsx_read.guess_header_row(st["book"], st["sheet"])
        t = xlsx_read.read_table(st["book"], st["sheet"], header_row=int(st["header_row"]))
    except FileNotFoundError:
        raise ToolRefused(f"ブックが見つかりません: {st['book']}") from None
    except KeyError:
        raise ToolRefused(f"シート「{st['sheet']}」がありません") from None
    hr = t.header_row
    rows = [
        {"r": hr, "hidden": False, "c": {c.letter: c.header for c in t.columns if c.header != ""}}
    ]
    rows += [
        {
            "r": row.r,
            "hidden": row.hidden,
            "c": {k: v for k, v in row.values.items() if v != ""},
        }
        for row in t.rows
    ]
    out = {
        "max_col": max((c.index for c in t.columns), default=0),
        "max_row": max((r["r"] for r in rows), default=0),
        "rows": rows,
        "hidden_cols": [c.letter for c in t.columns if c.hidden],
    }
    out = columns.overlay(s, out)
    s.table = out
    llm_context.refresh_sheets(s, str(st["book"]))
    hdr = {c.letter: str(c.header) for c in t.columns if str(c.header).strip()}
    hdr.update(columns.added_headers(s))
    if hdr != st.get("headers"):
        st["headers"] = hdr
        s.save()
    return out


def _blank_table(s: Sheet) -> dict[str, Any]:
    """ブックを開いていない新規の処理の表（見出しの行 1 行目だけ）。"""
    st = s.state
    if int(st.get("header_row") or 0) != 1:
        st["header_row"] = 1
    out = {"max_col": 0, "max_row": 1, "rows": [{"r": 1, "hidden": False, "c": {}}], "hidden_cols": []}
    out = columns.overlay(s, out)
    s.table = out
    hdr = columns.added_headers(s)
    if hdr != st.get("headers"):
        st["headers"] = hdr
        s.save()
    return out


def _row_map(s: Sheet) -> dict[int, dict[str, str]]:
    return {row["r"]: row["c"] for row in (s.table or {}).get("rows", [])}


def _headers(s: Sheet) -> dict[str, str]:
    return dict(_row_map(s).get(int(s.state["header_row"]), {}))


async def _move_added_cols(s: Sheet, snap: Any) -> None:
    proc = B.process_of(snap.doc)
    st = s.state
    if (
        proc["added_cols"]
        or proc["added_for"]
        or [proc["book"], proc["sheet"]] != list(st.get("added_for") or [])
    ):
        return
    s.app.logger.info(
        "moving added columns (state.json) into the board document: %s",
        ",".join(st["added_cols"]),
    )
    ops = [{"action": "set", "key": k, "value": st[k]} for k in ("added_cols", "added_for")]
    r = await s.app.board.apply(ops, snap.revision, by="human")
    if not getattr(r, "ok", False):
        s.app.logger.warning(
            "moving added columns to the board refused: %s", getattr(r, "message", "") or r
        )


def guard_bound(s: Sheet) -> None:
    """前のブック・シートに書き込み待ちが残っている間は別のブックでの実行・編集を断る。"""
    if s.bound is None or s.bound == (s.state.get("book"), s.state.get("sheet")):
        return
    _flush(s)
    if (
        s.bound is not None
        and s.bound != (s.state.get("book"), s.state.get("sheet"))
        and s.pending_writes
    ):
        raise ToolRefused(
            f"前のブック（{Path(str(s.bound[0])).name} の「{s.bound[1]}」）に書き込み待ちが "
            f"{len(s.pending_writes)} 件あります。Excel で閉じると書けます。書けてから流してください"
        )


def _split_addr(addr: str) -> tuple[str, int]:
    m = re.match(r"^([A-Z]{1,3})(\d+)$", addr)
    if not m:
        raise ValueError(f"bad cell address: {addr!r}")
    return m.group(1), int(m.group(2))


def _flush(s: Sheet) -> None:
    """書き込み待ちをブックへ（対象のセルだけ）。Excel で開かれていれば待つ。"""
    with s.write_lock:
        _flush_locked(s)


def _flush_locked(s: Sheet) -> None:
    if not s.pending_writes:
        return
    pending_batch = dict(s.pending_writes)
    book, sheet = s.bound or (s.state["book"], s.state["sheet"])
    if not book:
        s.app.logger.warning(
            "write waits: %d pending cell(s) but the process has no book yet", len(pending_batch)
        )
        return
    extra = columns.header_cells(s, book, sheet, pending_batch)
    try:
        n = write_cells(book, sheet, {**pending_batch, **extra})
    except BookLocked as e:
        s.run["locked"] = True
        s.run["message"] = str(e)
        s.app.logger.warning("write waits: %s", e)
        return
    s.run["locked"] = False
    columns.written(s, extra)
    for addr, v in pending_batch.items():
        if s.pending_writes.get(addr) == v:
            s.pending_writes.pop(addr, None)
        _letters, r = _split_addr(addr)
        if s.result_kind.get(str(r)) == "pending":
            s.result_kind[str(r)] = "written"
    s.app.logger.info("wrote %d cells to %s", n, Path(book).name)
    persist.tick(s, force=True)
    if not s.pending_writes and s.bound is not None and not s.run.get("running"):
        if s.bound != (s.state["book"], s.state["sheet"]):
            s.app.logger.info(
                "pending writes to %s done; switching to %s/%s",
                Path(book).name,
                Path(str(s.state["book"])).name,
                s.state["sheet"],
            )
            s.results.clear()
            s.result_kind.clear()
            s.human_cells.clear()
            s.table = None
            s.bound = None
            return
        s.bound = None
    if (book, sheet) != (s.state["book"], s.state["sheet"]):
        return
    rm = _row_map(s)
    for addr, v in pending_batch.items():
        letters, r = _split_addr(addr)
        if r in rm:
            rm[r][letters] = v


def _open_book_impl(s: Sheet, path: str) -> dict[str, Any]:
    s.sync()
    p = Path(str(path or "").strip().strip('"'))
    if not p.is_file():
        raise ToolRefused(f"ファイルがありません: {p}")
    suf = p.suffix.lower()
    if suf == ".csv":
        p = csv_io.csv_to_book(s, p)
    elif suf not in (".xlsx", ".xlsm"):
        raise ToolRefused("開けるのは .xlsx・.xlsm・.csv です")
    try:
        sheets = [{"name": x.name, "hidden": x.hidden} for x in xlsx_read.list_sheets(p)]
    except Exception as e:  # noqa: BLE001
        raise ToolRefused(f"ブックを読めません: {e}") from None
    if str(p) != s.state["book"]:
        if s.run["running"]:
            raise ToolRefused("いま行バッチ処理を実行中です。止めてから別のブックを開いてください")
        _flush(s)
        if s.pending_writes:
            raise ToolRefused(
                f"前のブック（{Path(s.state['book']).name}）に書き込み待ちが {len(s.pending_writes)} 件あります。"
                "Excel で閉じると書けます。書いてから開き直してください"
            )
        s.results.clear()
        s.result_kind.clear()
        s.human_cells.clear()
    s.state["book"] = str(p)
    names = [x["name"] for x in sheets]
    if s.state["sheet"] not in names:
        s.state["header_row"] = 0
        vis = [x["name"] for x in sheets if not x["hidden"]] or names
        s.state["sheet"] = vis[0] if vis else ""
    s.save()
    persist.tick(s, force=True)
    s.app.logger.info("opened book %s (%d sheets)", p.name, len(sheets))
    return {"sheets": sheets, "state": s.state, "locked": is_locked(p)}


def _table_data_impl(s: Sheet, sheet: str = "", header_row: int = 0) -> dict[str, Any]:
    s.sync()
    if sheet:
        if sheet != s.state["sheet"]:
            if s.run["running"] or s.pending_writes:
                raise ToolRefused("実行中・書き込み待ちがある間はシートを替えられません")
            s.results.clear()
            s.result_kind.clear()
            s.human_cells.clear()
        s.state["sheet"] = sheet
    if header_row and header_row > 0:
        s.state["header_row"] = int(header_row)
    elif sheet:
        s.state["header_row"] = 0
    s.save()
    persist.tick(s, force=True)
    t = _read_table(s)
    book = s.state["book"]
    if not book:
        return {
            "table": t,
            "headers": _headers(s),
            "sheets": [],
            "locked": False,
            "blank": True,
            **_snapshot(s),
        }
    return {
        "table": t,
        "headers": _headers(s),
        "sheets": [{"name": x.name, "hidden": x.hidden} for x in xlsx_read.list_sheets(book)],
        "locked": is_locked(book),
        **_snapshot(s),
    }


def build_app(environ: Mapping[str, str] | None = None, root: Path | None = None) -> App:
    """comp-sheet の `App` インスタンスを構築する。"""
    base = Path(root) if root is not None else ROOT
    app = App(base, environ=environ)
    app.gui(base / "web", open_on_start=False)
    board = app.whiteboard(
        format=B.FORMAT_NAME,
        suffix=B.SUFFIX,
        scratchpad=B.SCRATCHPAD,
        empty=B.empty,
        apply=B.apply,
        touches=B.touches,
        sniff=B.sniff,
        describe=B.describe,
        render_for_llm=llm_context.render(lambda: getattr(app, "_comp_sheet", None)),
        diff=B.diff,
        restore=B.restore,
    )
    app.expertise(**EXPERTISE_KWARGS)
    s = Sheet(app)
    app._comp_sheet = s  # type: ignore[attr-defined]

    @board.board.on_change
    def _on_board(_change: Any) -> None:
        s.sync()
        llm_context.schedule_refresh(s)

    @app.on_start
    async def _load() -> None:
        s.loop = asyncio.get_running_loop()
        await asyncio.to_thread(s.load)
        if app.board.snapshot() is None:
            await _open_first_process(app)
        snap = app.board.snapshot()
        if snap is not None and not B.process_of(snap.doc)["book"] and s.state.get("book"):
            app.logger.info("moving the previous process (state.json) into the board document")
            await asyncio.to_thread(shell_bridge.push, s)
        elif snap is not None and s.state.get("added_cols"):
            await _move_added_cols(s, snap)
        s.synced = None
        keep_cells = set(s.human_cells)
        old = (s.state.get("book"), s.state.get("sheet"))
        s.sync()
        if (s.state.get("book"), s.state.get("sheet")) == old:
            s.human_cells = keep_cells
        persist.restore(s)
        llm_context.schedule_refresh(s)

    # MCP 公開 2 ツール（comp_sheet_table・comp_sheet_batch）
    tools.register_tools(app, s)

    # GUI 専用ツール（@app.human_tool — MCP には公開しない）
    @app.human_tool
    def comp_sheet_open(caller: str, path: str) -> dict[str, Any]:
        """ブック（.xlsx/.xlsm/.csv）を開く。返りはシート一覧。"""
        return _open_book_impl(s, path)

    @app.human_tool
    def comp_sheet_pick_book(caller: str, path: str = "") -> dict[str, Any]:
        """GUI で選択したブックパスを開く。"""
        if not str(path or "").strip():
            raise ToolRefused("ブックのパスを指定してください")
        return _open_book_impl(s, path)

    @app.human_tool
    def comp_sheet_pick_ref(caller: str, path: str = "", sheet: str = "") -> dict[str, Any]:
        """GUI で選択した参考資料ファイルまたは別シートを処理の refs に追加する。"""
        return s.panels.add_material(path=path, sheet=sheet)

    @app.human_tool
    def comp_sheet_sheet(caller: str, sheet: str) -> dict[str, Any]:
        """シートを切り替えて表データを返す。"""
        return _table_data_impl(s, sheet=sheet)

    @app.human_tool
    def comp_sheet_header_row(caller: str, header_row: int) -> dict[str, Any]:
        """見出しの行番号を変更して表データを返す。"""
        return _table_data_impl(s, header_row=int(header_row))

    @app.human_tool
    def comp_sheet_table_data(caller: str, sheet: str = "", header_row: int = 0) -> dict[str, Any]:
        """シートを読んで表データ（全行）を返す。sheet・header_row 指定時は状態も更新。"""
        return _table_data_impl(s, sheet=sheet, header_row=header_row)

    @app.human_tool
    def comp_sheet_edit_cell(caller: str, addr: str, value: str) -> dict[str, Any]:
        """人がセルを直接編集する。すぐブックへ書き（ロック中は待機）、バッチ上書きから保護する。"""
        s.sync()
        guard_bound(s)
        if not s.state["book"]:
            new_book.ensure_book(s, "cell edit")
        if s.table is None:
            _read_table(s)
        try:
            col, r = _split_addr(addr.upper())
        except ValueError:
            raise ToolRefused(f"セルの番地が読めません: {addr}") from None
        if r <= int(s.state["header_row"] or 0):
            raise ToolRefused("見出しの行より上は直せません")
        s.human_cells.add(f"{col}{r}")
        s.pending_writes[f"{col}{r}"] = value
        res = s.results.get(str(r))
        if res and col in res:
            res.pop(col, None)
        rm = _row_map(s)
        if r in rm:
            if value:
                rm[r][col] = value
            else:
                rm[r].pop(col, None)
        s.save()
        _flush(s)
        persist.tick(s, force=True)
        s.emit("cell_edited", addr=addr, chars=len(value))
        app.logger.info("human edited %s (%d chars)", addr, len(value))
        return {**_snapshot(s), "locked": bool(s.run.get("locked"))}

    @app.human_tool
    def comp_sheet_add_row(caller: str) -> dict[str, Any]:
        """表の末尾に空の行を追加する。"""
        s.sync()
        if s.table is None:
            _read_table(s)
        hr = int(s.state.get("header_row") or 1)
        last = max((int(r.get("r") or hr) for r in (s.table or {}).get("rows", [])), default=hr)
        new_r = last + 1
        if s.table is not None:
            s.table.setdefault("rows", []).append({"r": new_r, "hidden": False, "c": {}})
            s.table["max_row"] = max(int(s.table.get("max_row") or 0), new_r)
        return {"ok": True, "row": new_r, "table": s.table, **_snapshot(s)}

    @app.human_tool
    async def comp_sheet_run(
        caller: str,
        mode: str = "all",
        rows: list[int] | None = None,
        on_filled: str = "",
    ) -> dict[str, Any]:
        """GUI ボタンから行バッチ処理（trial / all / redo）を開始する。"""
        return await batch.start_batch(s, mode=mode, rows=rows, how=on_filled)

    @app.human_tool
    def comp_sheet_stop(caller: str) -> dict[str, Any]:
        """実行中の行バッチ処理を止める（完了済みの行は残る）。"""
        return batch.cancel_batch(s)

    @app.human_tool
    def comp_sheet_flush(caller: str) -> dict[str, Any]:
        """書き込み待ちのセルをブックへ書き戻す（Excel を閉じた後に押す）。"""
        _flush(s)
        return _snapshot(s)

    @app.human_tool
    def comp_sheet_undo_trial(caller: str) -> dict[str, Any]:
        """直前の試し結果を取り消す（ブックには何もしない）。"""
        if s.run["running"]:
            raise ToolRefused("実行中は取り消せません（止めてから）")
        for r in [r for r, k in s.result_kind.items() if k == "trial"]:
            s.result_kind.pop(r, None)
            s.results.pop(r, None)
        prev, s.prev_trial = s.prev_trial, None
        for r, (res, kind) in (prev or {}).items():
            if r not in s.result_kind:
                s.results[r], s.result_kind[r] = res, kind
        s.run["message"] = "試しを取り消しました"
        persist.tick(s, force=True)
        app.logger.info("trial undone (restored %d earlier trial row(s))", len(prev or {}))
        return _snapshot(s)

    @app.human_tool
    def comp_sheet_status_gui(caller: str) -> dict[str, Any]:
        """GUI の定期ポーリング用ステータス（進捗・結果・ロック状態・table_rev）。"""
        s.sync()
        locked = is_locked(s.state["book"]) if s.state["book"] else False
        if s.pending_writes and not locked and not s.run["running"]:
            _flush(s)
        persist.tick(s)
        return {**_snapshot(s), "locked": locked}

    @app.human_tool
    def comp_sheet_reapply(
        caller: str, book: str, apply: bool = False, sheet: str = ""
    ) -> dict[str, Any]:
        """現在の処理を別のブックに当て直す。apply=False で計画を返し、True で適用する。"""
        from . import reapply as RA

        s.sync()
        p = Path(str(book or "").strip().strip('"'))
        if not p.is_file() or p.suffix.lower() not in (".xlsx", ".xlsm"):
            raise ToolRefused(f"開けるのは .xlsx と .xlsm のファイルです: {book}")
        plan = RA.plan_reapply(dict(s.state), str(p), sheet)
        if not plan.get("sheet"):
            raise ToolRefused("当てられるシートが見つかりません")
        if not apply:
            return plan
        if s.run["running"]:
            raise ToolRefused("いま実行中です。止めてから当ててください")
        if str(p) != s.state["book"]:
            _flush(s)
            if s.pending_writes:
                raise ToolRefused(
                    f"前のブックに書き込み待ちが {len(s.pending_writes)} 件あります。Excel で閉じると書けます"
                )
        mp = dict(plan.get("mapping") or {})
        mp.update(plan.get("suggest") or {})
        st = s.state
        names = {x.name for x in xlsx_read.list_sheets(p)}
        st.update(
            {
                "book": str(p),
                "sheet": plan["sheet"],
                "header_row": int(plan.get("header_row") or 0),
                "instruction": plan.get("instruction") or "",
                "filters": plan.get("filters") or [],
                "lookup": plan.get("lookup") or {},
                "read_cols": [mp[c] for c in st.get("read_cols") or [] if c in mp],
                "write_cols": [mp[c] for c in st.get("write_cols") or [] if c in mp],
                "headers": {**(plan.get("new_headers") or {}), **(plan.get("add_cols") or {})},
                "added_cols": dict(plan.get("add_cols") or {}),
                "added_for": [str(p), plan["sheet"]],
            }
        )
        st["read_cols"] = [c for c in st["read_cols"] if c not in st["write_cols"]]
        st["refs"] = [
            r for r in st.get("refs") or [] if not str(r).startswith("sheet:") or str(r)[6:] in names
        ]
        s.results.clear()
        s.result_kind.clear()
        s.human_cells.clear()
        s.table = None
        s.bound = None
        s.save()
        persist.tick(s, force=True)
        app.logger.info(
            "reapplied process to %s/%s (mapped %d, missing %d, ambiguous %d)",
            p.name,
            plan["sheet"],
            len(plan.get("mapping") or {}),
            len(plan.get("missing") or []),
            len(plan.get("ambiguous") or []),
        )
        return {
            "plan": plan,
            "state": st,
            "sheets": [{"name": x.name, "hidden": x.hidden} for x in xlsx_read.list_sheets(p)],
        }

    @app.human_tool
    def comp_sheet_export_csv_dialog(caller: str, path: str, text: str) -> dict[str, Any]:
        """人が保存ダイアログで選んだパスへ CSV を書き出す（GUI 専用）。"""
        p = Path(str(path or "").strip().strip('"'))
        if not p.parent.is_dir():
            raise ToolRefused(f"書き出す先のフォルダがありません: {p.parent}")
        p.write_text(text, encoding="utf-8", newline="")
        app.logger.info("exported %d chars to %s", len(text), p.name)
        return {"ok": True, "path": str(p)}

    columns.register(app, s)
    paste.register(app, s)
    csv_io.register(app, s)
    return app
