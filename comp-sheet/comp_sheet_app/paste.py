"""表に範囲を貼る（Excel・TSV からコピーした範囲）・貼り付けの取り消し・空の行を足す。

貼る: 左上のセル（at_col・at_row。無ければ A 列の、いま値がある最後の行の次）から、貼った範囲をブックへ書く（対象のセルだけ）。
header=True なら先頭の行を見出し（見出しの行のセル）として使う。新規の処理（ブックが無い）は、見出しを足した列にしてから
`new_book.ensure_book` で新しい xlsx を作り、そこへ書く。書いた後は表を読み直して返す。
直前の貼り付けの元のセル値は `s._last_paste` に控え、`comp_sheet_undo_paste` で元に戻せる。
"""

from __future__ import annotations

from typing import Any

from comp_sdk import ToolRefused

from . import new_book
from .xlsx_write import _col_name, _col_num

MAX_CELLS = 200_000


def _cells_of(rows: Any) -> list[list[str]]:
    if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
        raise ToolRefused("貼る範囲は行の並び（[[値, …], …]）で渡してください")
    out = [[("" if v is None else str(v)) for v in r] for r in rows]
    while out and not any(v.strip() for v in out[-1]):
        out.pop()  # Excel のコピーの末尾の空の行
    return out


def last_row(s: Any) -> int:
    """見出しの行と、値がある最後の行の大きい方。"""
    t = s.table or {}
    hr = int(s.state.get("header_row") or 0)
    used = [r["r"] for r in t.get("rows", []) if r["r"] > hr and any(v != "" for v in r["c"].values())]
    return max(used + [hr])


def paste(s: Any, rows: Any, header: bool = False, at_col: str = "", at_row: int = 0) -> dict[str, Any]:
    from . import app as _app

    s.sync()
    if s.run.get("running"):
        raise ToolRefused("いま流しています。止めてから貼ってください")
    _app.guard_bound(s)
    cells = _cells_of(rows)
    if not cells or not any(v.strip() for r in cells for v in r):
        raise ToolRefused("貼る値がありません")
    if sum(len(r) for r in cells) > MAX_CELLS:
        raise ToolRefused(f"一度に貼れるのは {MAX_CELLS} セルまでです")
    _app._read_table(s)
    st = s.state
    hr = int(st.get("header_row") or 0) or 1
    letter = str(at_col or "A").strip().upper().removesuffix("列") or "A"
    if not letter.isalpha() or len(letter) > 3:
        raise ToolRefused(f"貼る列が読めません: {at_col}")
    c0 = _col_num(letter)
    if c0 + max(len(r) for r in cells) - 1 > 702:
        raise ToolRefused("これ以上右には貼れません（ZZ 列まで）")
    head_cells: dict[str, str] = {}
    if header:
        heads, cells = cells[0], cells[1:]
        for i, h in enumerate(heads):
            if h.strip():
                head_cells[_col_name(c0 + i)] = h.strip()
    if not st.get("book") and head_cells:
        st["added_cols"] = {**(st.get("added_cols") or {}), **head_cells}  # 新しいブックの 1 行目になる
        st["added_for"] = ["", ""]
        head_cells = {}
    r0 = int(at_row) if at_row and int(at_row) > hr else last_row(s) + 1
    new_book.ensure_book(s, "paste")
    _app._read_table(s)
    rm = _app._row_map(s)
    prev_cells: dict[str, str] = {}
    writes: dict[str, str] = {}
    for c, h in head_cells.items():
        addr = f"{c}{hr}"
        prev_cells[addr] = str(rm.get(hr, {}).get(c, ""))
        writes[addr] = h
    for j, row in enumerate(cells):
        r = r0 + j
        for i, v in enumerate(row):
            col = _col_name(c0 + i)
            old_v = str(rm.get(r, {}).get(col, ""))
            if v != "" or old_v != "":  # 空のセルは、そこに値があるときだけ消す
                addr = f"{col}{r}"
                prev_cells[addr] = old_v
                writes[addr] = v
    s._last_paste = {"book": st["book"], "sheet": st["sheet"], "prev": prev_cells}
    for addr in writes:
        s.human_cells.discard(addr)
    s.pending_writes.update(writes)
    _app._flush(s)
    s.table = None
    s.table_rev = getattr(s, "table_rev", 0) + 1
    t = _app._read_table(s)
    s.emit("saved")
    s.app.logger.info("pasted %d row(s) x %d col(s) at %s%d (header=%s, %d cells)", len(cells),
                      max((len(r) for r in cells), default=0), letter, r0, header, len(writes))
    return {"ok": True, "book": st["book"], "sheet": st["sheet"], "rows": len(cells), "at": f"{letter}{r0}",
            "table": t, "headers": _app._headers(s), "locked": bool(s.run.get("locked")), **_app._snapshot(s)}


def undo_paste(s: Any) -> dict[str, Any]:
    """直前の貼り付けを取り消し、元のセル値に戻す。"""
    from . import app as _app

    s.sync()
    if s.run.get("running"):
        raise ToolRefused("いま流しています。止めてから取り消してください")
    _app.guard_bound(s)
    last = getattr(s, "_last_paste", None)
    st = s.state
    if not last or last.get("book") != st.get("book") or last.get("sheet") != st.get("sheet"):
        raise ToolRefused("取り消せる貼り付けがありません")
    prev: dict[str, str] = dict(last.get("prev") or {})
    if not prev:
        raise ToolRefused("取り消せる貼り付けがありません")
    for addr in prev:
        s.human_cells.discard(addr)
    s.pending_writes.update(prev)
    s._last_paste = None
    _app._flush(s)
    s.table = None
    s.table_rev = getattr(s, "table_rev", 0) + 1
    t = _app._read_table(s)
    s.emit("saved")
    s.app.logger.info("undid last paste (%d cells restored)", len(prev))
    return {"ok": True, "restored": len(prev), "book": st["book"], "sheet": st["sheet"],
            "table": t, "headers": _app._headers(s), "locked": bool(s.run.get("locked")), **_app._snapshot(s)}


def register(app: Any, s: Any) -> None:
    @app.human_tool
    def comp_sheet_paste(caller: str, rows: list, header: bool = False, at_col: str = "", at_row: int = 0) -> dict:
        """表に範囲を貼る（Excel・TSV からコピーした範囲を [[値, …], …] で）。header=True なら先頭の行を見出しにする。
        at_col・at_row は左上のセル（無ければ A 列の、値がある最後の行の次）。ブックが無い新規の処理は新しい xlsx を作って書く。"""
        return paste(s, rows, header, at_col, at_row)

    @app.human_tool
    def comp_sheet_undo_paste(caller: str) -> dict:
        """直前の貼り付けを取り消し、元のセル値に戻す。"""
        return undo_paste(s)

    @app.human_tool
    def comp_sheet_save_book(caller: str) -> dict:
        """新規の処理の表を新しいブック（住み家の xlsx）に書く（もうブックがあれば何もしない）。返りはブックのパスと表。"""
        from . import app as _app
        s.sync()
        made = not s.state.get("book")
        path = new_book.ensure_book(s, "save")
        t = _app._read_table(s)
        return {"ok": True, "book": path, "created": made, "sheet": s.state["sheet"], "table": t,
                "headers": _app._headers(s), **_app._snapshot(s)}
