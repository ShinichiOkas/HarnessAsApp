"""comp-sheet の MCP 公開 2 ツール（`comp_sheet_table`・`comp_sheet_batch`）と表編集の芯 `edit_table`。

MCP 公開ツール合計: 共通 6 本（`comp_sheet_docs/read/write/reply/listen/materials`）＋ ここ 2 本 ＝ 8 本（上限 8）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused

from . import (
    batch,
    columns,
    csv_export,
    derived_ops,
    derived_sheets,
    new_book,
    outside,
    row_notes,
    shell_bridge,
    source_guard,
    sources,
    table_lookup,
    table_ops,
    xlsx_add_sheet,
    xlsx_read,
)
from .xlsx_write import BookLocked, is_locked, write_cells

RETURN_MAX = 3500


def _letter(n: int) -> str:
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _heads(t: dict[str, Any]) -> dict[str, str]:
    return {c["letter"]: c["header"] for c in t.get("columns") or [] if c.get("header")}


def _remap(s: Any, old: dict[str, str], new: dict[str, str]) -> None:
    """読む列・書く列・絞り込みを見出しで新しい列へ写す（見出しが消えた列は外す）。"""
    by_head = {h: c for c, h in new.items()}
    move = {c: by_head[h] for c, h in old.items() if h in by_head}
    st = s.state
    st["read_cols"] = [move[c] for c in st.get("read_cols") or [] if c in move]
    st["write_cols"] = [
        move[c]
        for c in st.get("write_cols") or []
        if c in move and move[c] not in st["read_cols"]
    ]
    st["filters"] = [
        {**f, "col": move[f["col"]]}
        for f in st.get("filters") or []
        if f.get("col") in move
    ]


def current_table(s: Any) -> dict[str, Any]:
    """いまの表を `table_ops` の形で返す。ブックが無ければ足した列だけの空の表。"""
    from . import app as _app

    t = _app._read_table(s)
    st = s.state
    hr = int(st.get("header_row") or 1)
    heads = next((r["c"] for r in t.get("rows", []) if r["r"] == hr), {})
    n = int(t.get("max_col") or 0)
    cols = [{"letter": _letter(i), "header": str(heads.get(_letter(i), ""))} for i in range(1, n + 1)]
    while cols and cols[-1]["header"] == "" and not any(
        r["c"].get(cols[-1]["letter"]) for r in t.get("rows", [])
    ):
        cols.pop()
    rows = [
        {"r": r["r"], "c": {k: str(v) for k, v in r["c"].items() if v != ""}}
        for r in t.get("rows", [])
        if r["r"] > hr and any(v != "" for v in r["c"].values())
    ]
    book = str(st.get("book") or "")
    made = bool(book) and new_book.made_here(book)
    if made:
        try:
            ft = xlsx_read.read_table(book, str(st.get("sheet") or ""), header_row=hr, formulas=True)
            fm = {r.r: r.formulas for r in ft.rows if r.formulas}
        except Exception as e:  # noqa: BLE001
            s.app.logger.warning(
                "edit table: formulas of %s not read; they are carried as values: %s",
                Path(book).name,
                e,
            )
            fm = {}
        by_r = {row["r"]: row for row in rows}
        for r, f in fm.items():
            row = by_r.get(r)
            if row is None:
                row = {"r": r, "c": {}}
                rows.append(row)
                by_r[r] = row
            row["c"].update(f)
        rows.sort(key=lambda x: x["r"])
    return {
        "sheet": str(st.get("sheet") or new_book.SHEET_NAME),
        "header_row": hr,
        "columns": cols,
        "rows": rows,
        "keep_layout": bool(book) and not made,
    }


def _lookup_counts(ops: list[dict[str, Any]]) -> dict[str, Any]:
    got = table_lookup.reports(ops)
    return {"lookups": [dict(r) for r in got]} if got else {}


def fit_return(out: dict[str, Any]) -> dict[str, Any]:
    """返り値をコンパクトなサイズに収める。"""
    for keep in (5, 0):
        if len(str(out)) <= RETURN_MAX:
            return out
        for rep in out.get("lookups") or []:
            rep["unmatched_rows"] = rep["unmatched_rows"][:keep]
            rep["ambiguous_rows"] = rep["ambiguous_rows"][:keep]
    if len(str(out)) <= RETURN_MAX:
        return out
    cols = list(out.get("columns") or [])
    out["n_columns"] = len(cols)
    out["columns"] = cols[:40]
    out["applied"] = str(out.get("applied") or "")[:1500]
    while out["columns"] and len(str(out)) > RETURN_MAX:
        out["columns"] = out["columns"][: len(out["columns"]) // 2]
    if len(str(out)) > RETURN_MAX and out.get("refused"):
        out["refused"] = [str(r)[:200] for r in out["refused"][:5]]
    if len(str(out)) > RETURN_MAX and out.get("sheet_ops"):
        out["sheet_ops"] = "足したシートを作った op は、盤の「この道具が足したシートと、作った op」を見る"
    return out


def edit_table(s: Any, ops: Any, why: str, target: str | None = None) -> dict[str, Any]:
    """op の束を表に当ててブックへ書く（ワーカースレッドで呼ぶ）。"""
    from . import app as _app

    if not isinstance(ops, list) or not ops or not all(isinstance(o, dict) for o in ops):
        raise ToolRefused(
            'ops は op の並びです（例 [{"op": "create_table", "columns": ["氏名"], "rows": [["山田"]]}]）'
        )
    s.sync()
    if s.run.get("running"):
        raise ToolRefused("いま行バッチ処理を実行中です。止めてから表を変えてください")
    _app.guard_bound(s)
    if s.pending_writes:
        _app._flush(s)
        if s.pending_writes:
            raise ToolRefused(
                f"書き込み待ちが {len(s.pending_writes)} 件あります（Excel で開かれている）。閉じてから表を変えてください"
            )
    st = s.state
    target = None if target is None else str(target).strip()
    if target and st.get("book") and target != str(st.get("sheet") or ""):
        s.app.logger.warning(
            "edit table (%s): refused; the caller named a sheet that is not the open one", why
        )
        return {
            "ok": False,
            "applied": "",
            "refused": [source_guard.wrong_target(str(st.get("sheet") or ""), target)],
            "book": st.get("book", ""),
            "sheet": st.get("sheet", ""),
        }
    before = current_table(s)
    fresh = False
    if ops[0].get("op") == "create_table" and (before["columns"] or before["rows"]):
        before = {
            "sheet": new_book.SHEET_NAME,
            "header_row": 1,
            "columns": [],
            "rows": [],
            "keep_layout": False,
        }
        fresh = True
    if before.get("keep_layout"):
        before = derived_sheets.tag_source(before)
    ops = sources.attach(
        s,
        ops,
        str(st.get("book") or ""),
        (str(st.get("sheet") or ""), int(st.get("header_row") or 0)),
    )
    after, fails = table_ops.apply(before, ops)
    if before.get("keep_layout"):
        to_new, fails = derived_sheets.settle(before, ops, fails)
        if to_new:
            got = derived_sheets.into_new_sheet(s, Path(str(st["book"])), before, ops, why)
            if got.get("ok"):
                got.update(_lookup_counts(ops))
            return fit_return(got)
    applied = [o for o in ops if not any(f["op"] is o for f in fails)]
    reasons = derived_sheets.op_reasons(fails)
    if not applied:
        s.app.logger.info("edit table (%s): nothing applied; %d refused", why, len(fails))
        return {
            "ok": False,
            "applied": "",
            "refused": reasons,
            "book": st.get("book", ""),
            "sheet": st.get("sheet", ""),
        }
    old_book = str(st.get("book") or "")
    old_heads = dict(st.get("headers") or {})
    extra = list(after.get("extra_sheets") or [])
    after_main = {k: v for k, v in after.items() if k != "extra_sheets"}
    whole = fresh or not old_book or not before.get("keep_layout")
    if whole:
        kept_book = None if fresh or not old_book else Path(old_book)
        extra, taken = new_book.usable_aggregates(
            s, kept_book, str(after_main.get("sheet") or new_book.SHEET_NAME), extra
        )
        if taken:
            usable = {str(x.get("sheet") or "") for x in extra}
            applied = [
                o
                for o in applied
                if o.get("op") != "aggregate" or derived_sheets.extra_for_op(o) in usable
            ]
            reasons += taken
            if not applied:
                s.app.logger.info(
                    "edit table (%s): the aggregate names are taken; nothing written", why
                )
                return {
                    "ok": False,
                    "applied": "",
                    "refused": reasons,
                    "book": old_book,
                    "sheet": st.get("sheet", ""),
                }
    added = columns.added_headers(s)
    waiting = 0
    added_left: dict[str, str] = {}
    only_added = False
    recorded: dict[str, str] = {}
    unchanged = False
    claimed: dict[str, Any] = {}
    if whole:
        left = None
        if fresh and old_book and not new_book.made_here(old_book):
            name_was = str(st.get("sheet") or "")
            left = (Path(old_book), name_was, xlsx_add_sheet.sheet_digest(old_book, name_was))
        if fresh or not old_book:
            folder, name = new_book.folder_and_name(s)
            path = new_book.free_path(folder, name)
            new_book.create(path, {}, str(after_main.get("sheet") or new_book.SHEET_NAME))
            gen = None
        else:
            path = Path(old_book)
            if is_locked(path):
                raise ToolRefused(f"{path.name} が Excel で開かれています。閉じてから表を変えてください")
            gen = new_book.keep_generation(s, path)
        with s.app.artifacts.writing(path):
            new_book.rewrite_sheets(
                path,
                [after_main] + extra,
                drop=(
                    str(st.get("sheet") or "")
                    if not fresh and old_book and str(st.get("sheet") or "") != after_main.get("sheet")
                    else ""
                ),
            )
        new_book.remember_sheets(s, path, extra)
        if gen is not None:
            s.app.logger.info("edit table: previous %s kept as %s", path.name, gen.name)
        if left:
            ok_left, changed = source_guard.claim(s, *left)
            if not ok_left:
                claimed["source_changed"] = changed
    else:
        path = Path(old_book)
        if after_main.get("sheet") != before["sheet"]:
            reasons.append("シート名は人が開いたブックでは変えません")
            after_main["sheet"] = before["sheet"]
        writes = table_ops.cell_writes(before, after_main)
        after_heads = _heads(after_main)
        if writes:
            hr = int(before.get("header_row") or 1)
            writes.update({f"{c}{hr}": after_heads[c] for c in added if c in after_heads})
        else:
            added_left = dict(added)
        why_not = (
            source_guard.refusal(
                str(before["sheet"]),
                writes,
                applied,
                target,
                list(derived_sheets.replaceable(s, path, str(before["sheet"]))),
            )
            if writes
            else ""
        )
        if why_not:
            return fit_return(
                {
                    "ok": False,
                    "applied": "",
                    "refused": reasons + [why_not],
                    "book": old_book,
                    "sheet": st.get("sheet", ""),
                }
            )
        digest = xlsx_add_sheet.sheet_digest(path, before["sheet"])
        if writes:
            gen = new_book.keep_generation(s, path)
            hr_was = int(before.get("header_row") or 1)
            was = {
                f"{c}{row['r']}": v
                for row in before.get("rows") or []
                for c, v in row["c"].items()
            }
            was.update(
                {
                    f"{c['letter']}{hr_was}": c["header"]
                    for c in before.get("columns") or []
                    if c.get("header") and c["letter"] not in added
                }
            )
            if gen is None or not source_guard.remember(
                s,
                path,
                str(before["sheet"]),
                digest,
                {a: str(was.get(a, "")) for a in writes},
                gen.name,
            ):
                s.app.logger.warning(
                    "edit table (%s): no copy or no record of %s; nothing written", why, path.name
                )
                return {
                    "ok": False,
                    "applied": "",
                    "book": old_book,
                    "sheet": st.get("sheet", ""),
                    "refused": reasons + ["何も書いていません。書き換える前の版か控えを住み家に残せませんでした"],
                }
        for addr in writes:
            s.human_cells.discard(addr)
        try:
            with s.write_lock, s.app.artifacts.writing(path):
                write_cells(path, before["sheet"], writes, formulas=True, numbers=True)
        except BookLocked as e:
            s.app.logger.warning("edit table: %s; the cells wait (written as text later)", e)
            s.pending_writes.update(writes)
            s.run["locked"] = True
            waiting = len(writes)
            had = _heads(before)
            added_left = {c: h for c, h in after_heads.items() if c in added or c not in had}
        if extra:
            names, applied, more = derived_sheets.add_aggregates(
                s, path, extra, applied, before["sheet"]
            )
            reasons += more
            extra = [x for x in extra if x.get("sheet") in names]
            if not applied:
                s.app.logger.info(
                    "edit table (%s): nothing writable on the opened book; nothing changed (%s)",
                    why,
                    "; ".join(reasons),
                )
                return {
                    "ok": False,
                    "applied": "",
                    "refused": reasons,
                    "book": old_book,
                    "sheet": st.get("sheet", ""),
                }
            only_added = bool(extra) and not writes
            recorded = derived_ops.note_added(
                s, path, str(before["sheet"]), [str(x.get("sheet")) for x in extra], applied
            )
        ok_source, changed = source_guard.claim(s, path, str(before["sheet"]), digest)
        claimed = {"source_unchanged": True} if ok_source else {"source_changed": changed}
        unchanged = not writes and not extra
        if unchanged:
            s.app.logger.info("edit table (%s): no cell changes on the opened book", why)

    new_heads = _heads(after_main)
    st.update(
        {
            "book": str(path),
            "sheet": str(after_main.get("sheet") or before["sheet"]),
            "header_row": int(after_main.get("header_row") or 1),
            "added_cols": added_left,
            "added_for": [str(path), str(after_main.get("sheet") or before["sheet"])],
            "headers": new_heads,
        }
    )
    _remap(s, old_heads, new_heads)
    if whole:
        s.results.clear()
        s.result_kind.clear()
        s.human_cells.clear()
        s.bound = None
    s.table = None
    s.table_rev = getattr(s, "table_rev", 0) + 1
    s.save()
    _app._read_table(s)
    s.emit("saved")
    summary = table_ops.describe(applied)
    s.app.logger.info(
        "edit table (%s): %s/%s %d op(s) applied, %d refused, %d rows x %d cols%s",
        why,
        path.name,
        st["sheet"],
        len(applied),
        len(fails),
        len(after_main.get("rows") or []),
        len(new_heads),
        " (new book)" if str(path) != old_book else "",
    )
    out: dict[str, Any] = {
        "ok": True,
        "applied": summary,
        "refused": reasons,
        "book": str(path),
        "sheet": st["sheet"],
        "new_book": str(path) != old_book,
        "rows": len(after_main.get("rows") or []),
        "columns": [c["header"] for c in after_main.get("columns") or []],
        "extra_sheets": [x.get("sheet") for x in extra],
        "table_rev": s.table_rev,
        **claimed,
    }
    for key, text in (
        ("replaced", derived_sheets.replaced_note(extra)),
        ("left_out", derived_sheets.left_out_note(extra)),
    ):
        if text:
            out[key] = text
    if not any(o.get("op") == "aggregate" for o in applied):
        for k in ("duplicates_counted", "not_counted"):
            after_main.pop(k, None)
    out.update(row_notes.notes(after_main, len(before.get("rows") or [])))
    out.update(_lookup_counts(applied))
    out.update(recorded)
    if only_added:
        out["only_added"] = True
    if unchanged:
        out["unchanged"] = True
    if waiting:
        out["waiting"] = waiting
        out["note"] = (
            f"{path.name} が Excel で開かれているので、まだブックに書けていません（{waiting} セルが書き込み待ち）"
        )
    if fresh:
        kept = "には今回は書かず" if out.get("source_changed") else "はそのままにして"
        out["note"] = f"前の表（{Path(old_book).name}）{kept}、新しいブックに作りました"
    return fit_return(out)


def chat_line(got: dict[str, Any]) -> str:
    if not got.get("ok"):
        return "表の操作は当てられませんでした: " + "／".join(got.get("refused") or [])
    if got.get("result_sheet"):
        return derived_sheets.chat_line(got)
    where = f"{Path(got['book']).name} の「{got['sheet']}」"
    changes = str(got.get("applied") or "").replace("\n", "／")
    if got.get("waiting"):
        line = (
            f"{Path(got['book']).name} が Excel で開かれているので、まだブックに書けていません"
            f"（{where}・書き込み待ち {got['waiting']} セル。Excel で閉じると書きます）: {changes}"
        )
    elif got.get("unchanged"):
        line = f"{where} は変わっていません（変わるセルがありませんでした）: {changes}"
    elif got.get("only_added"):
        kept = f"（元のシート「{got['sheet']}」は変えていない）" if got.get("source_unchanged") else ""
        line = (
            f"{Path(got['book']).name} に新しいシート「{'」「'.join(got['extra_sheets'])}」を足しました"
            f"{kept}: {changes}"
        )
    else:
        line = (
            f"表を変えました（{where}・{got['rows']} 行 × "
            f"{got.get('n_columns') or len(got['columns'])} 列）: {changes}"
        )
    for key in (
        "source_changed",
        "replaced",
        "left_out",
        "removed",
        "kept_in_place",
        "duplicates_counted",
        "not_counted",
        "formula_over_subtotals",
        "order_note",
    ):
        if got.get(key):
            line += "。" + str(got[key])
    if got.get("new_book"):
        line += "（住み家に新しいブックを作りました）"
    if got.get("refused"):
        line += "。当てられなかった op: " + "／".join(got["refused"])
    return line


def _status_payload(s: Any, limit: int = 20) -> dict[str, Any]:
    from . import app as _app

    s.sync()
    outside.check(s)
    st = s.state
    if st.get("book") and s.table is None:
        try:
            _app._read_table(s)
        except Exception as e:  # noqa: BLE001
            s.app.logger.warning("table status: could not read table: %s", e)
    t = s.table or {}
    hr = int(st.get("header_row") or 0)
    data_rows = [
        r
        for r in t.get("rows") or []
        if int(r.get("r") or 0) > hr and any(str(v) != "" for v in (r.get("c") or {}).values())
    ]
    n_preview = max(1, min(50, int(limit or 20)))
    preview = [{"row": r["r"], "values": dict(r["c"])} for r in data_rows[:n_preview]]
    return {
        "ok": True,
        "book": st.get("book", ""),
        "sheet": st.get("sheet", ""),
        "header_row": hr,
        "headers": _app._headers(s) if s.table is not None else dict(st.get("headers") or {}),
        "row_count": len(data_rows),
        "table_rev": getattr(s, "table_rev", 0),
        "pending_writes": len(s.pending_writes),
        "locked": is_locked(st["book"]) if st.get("book") else False,
        "run": dict(s.run),
        "preview": preview,
        **({"human_edits_changed": s.changed_edits} if s.changed_edits else {}),
    }


def register_tools(app: Any, s: Any) -> list[str]:
    """MCP 公開 2 ツール（`comp_sheet_table`・`comp_sheet_batch`）を登録する。"""

    @app.tool(
        description=(
            "Excel の表を操作・参照・CSV 書き出しする統合ツール。"
            "action='status' で開いているブック・シート・見出し・行数・進捗・先頭プレビューを返す。"
            "action='sync' で、自分で作った・書き換えた xlsx を盤と GUI へ反映して出来を検査する（path は別のブックに替えるときのフルパス）。"
            "action='edit' で ops（create_table/add_rows/delete_rows/set_cells/add_column/delete_column/"
            "move_column/sort/dedupe/aggregate/lookup）を適用する（人が開いたブックの元シート直接書換時は sheet を指定）。"
            "action='read' で同じブックの別シート（sheet）または別ブック（path）を start_row から読み取る。"
            "action='export_csv' で住み家へ CSV 書き出し（where / columns で絞り込み可）。"
        )
    )
    async def comp_sheet_table(
        caller: str,
        action: str = "status",
        ops: list[dict[str, Any]] | None = None,
        sheet: str = "",
        path: str = "",
        start_row: int = 1,
        limit: int = 100,
        where: dict[str, Any] | None = None,
        columns: list[str] | None = None,
    ) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            await app.ensure_ui()
            return await asyncio.to_thread(_status_payload, s, limit)
        if act == "edit":
            got = await asyncio.to_thread(edit_table, s, ops, caller, str(sheet or ""))
            shell_bridge.chat(s, "system", chat_line(got))
            shell_bridge.pulse_bump(s)
            await app.ensure_ui()
            return got
        if act == "sync":
            got = await asyncio.to_thread(outside.sync_book, s, str(path or ""), caller)
            shell_bridge.chat(s, "system", outside.chat_line(got))
            shell_bridge.pulse_bump(s)
            await app.ensure_ui()
            status = await asyncio.to_thread(_status_payload, s, limit)
            return {**status, **got}
        if act == "read":
            res = await asyncio.to_thread(
                sources.read_view, s, str(path or ""), str(sheet or ""), int(start_row or 0)
            )
            if res.get("ok") and limit and int(limit) > 0 and isinstance(res.get("tsv"), str):
                lines = res["tsv"].splitlines()
                max_lines = int(limit) + 1  # 先頭 1 行は見出し
                if len(lines) > max_lines:
                    res["tsv"] = "\n".join(lines[:max_lines])
                    try:
                        res["next_row"] = int(lines[max_lines].split("\t", 1)[0])
                    except ValueError:
                        pass
            return res
        if act == "export_csv":
            got = await asyncio.to_thread(csv_export.export, s, str(sheet or ""), where, columns)
            shell_bridge.chat(s, "system", csv_export.chat_line(got))
            return got
        raise ToolRefused(f"未対応の action です: {action!r}（status / sync / edit / read / export_csv）")

    @app.tool(
        description=(
            "Excel の各行をホスト AI がチャンク単位で処理して書き戻す行バッチ処理ツール。"
            "action='status' で進捗確認、"
            "action='start' でバッチ開始（mode: 'trial'|'all'|'redo', rows, on_filled: 'skip'|'overwrite'）、"
            "action='next' で次の行チャンク（limit: 1〜100、既定 20）と指示・見出し・参考資料を取得、"
            "action='submit' で処理結果 results={'2': {'G': '分類A', ...}}（および失敗行 errors）を書き戻し、"
            "action='cancel' で中断する。"
        )
    )
    async def comp_sheet_batch(
        caller: str,
        action: str = "status",
        mode: str = "trial",
        rows: list[int] | None = None,
        on_filled: str = "skip",
        limit: int = 20,
        results: dict[str, dict[str, str]] | None = None,
        errors: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            return batch.batch_status(s)
        if act == "start":
            await app.ensure_ui()
            return await batch.start_batch(s, mode=mode, rows=rows, how=on_filled)
        if act == "next":
            return batch.next_chunk(s, limit=limit)
        if act == "submit":
            return await asyncio.to_thread(batch.submit_results, s, results, errors)
        if act == "cancel":
            return await asyncio.to_thread(batch.cancel_batch, s)
        raise ToolRefused(f"未対応の action です: {action!r}（status / start / next / submit / cancel）")

    return ["comp_sheet_table", "comp_sheet_batch"]
