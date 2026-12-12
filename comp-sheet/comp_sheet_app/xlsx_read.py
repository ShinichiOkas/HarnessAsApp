"""ブックを読む部品（読むだけ・書き戻さない・保存しない）。

openpyxl の load_workbook(read_only=False, data_only=True) で読む。
read_only だと行・列の非表示や結合が取れないので False。
"""
from __future__ import annotations

import datetime as _dt
import logging
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import range_boundaries

_log = logging.getLogger(__name__)


@dataclass
class SheetInfo:
    name: str
    max_row: int
    max_col: int
    hidden: bool


@dataclass
class Column:
    letter: str
    index: int
    header: str
    hidden: bool


@dataclass
class Row:
    r: int
    hidden: bool
    values: dict[str, str] = field(default_factory=dict)
    formulas: dict[str, str] = field(default_factory=dict)  # 列の記号 → 式（"=B2*2"）。read_table(formulas=True) のときだけ入る


@dataclass
class Table:
    sheet: str
    header_row: int
    columns: list[Column]
    rows: list[Row]
    # 式があるのに計算済みの値が無いセル（"C2" …）。Excel が開いて保存するまで値は出ない。formulas=True のときだけ入る
    uncomputed: list[str] = field(default_factory=list)


def _load(path):
    return load_workbook(path, read_only=False, data_only=True)


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, _dt.datetime):
        if v.time() == _dt.time(0):
            return v.strftime("%Y-%m-%d")
        return v.strftime("%Y-%m-%d %H:%M")
    if isinstance(v, _dt.date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, _dt.time):
        return v.strftime("%H:%M")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return format(v, ".15g")
    return str(v)


def _guess(ws, scan: int) -> int:
    best_row, best = 1, -1
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=scan, values_only=True), start=1):
        n = sum(1 for v in row if isinstance(v, str) and v.strip() != "")
        if n > best:
            best, best_row = n, i
    return best_row


def _list_sheets_full(path) -> list[SheetInfo]:
    wb = _load(path)
    try:
        return [
            SheetInfo(ws.title, ws.max_row or 0, ws.max_column or 0, ws.sheet_state != "visible")
            for ws in wb.worksheets
        ]
    finally:
        wb.close()


def guess_header_row(path, sheet: str, scan: int = 20) -> int:
    """上から scan 行で、文字の入ったセルが最も多い行（同数なら上）。"""
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return _guess(wb[sheet], scan)
    finally:
        wb.close()


def _hidden_cols(ws) -> set[int]:
    out: set[int] = set()
    for key, dim in ws.column_dimensions.items():
        if not dim.hidden:
            continue
        lo = dim.min or column_index_from_string(key)
        hi = dim.max or lo
        out.update(range(lo, min(hi, lo + 20000) + 1))
    return out


def _read_table_full(path, sheet: str, header_row: int | None = None, max_rows: int | None = None) -> Table:
    """全部読む縮退経路（遅いが、zip を直接読めないブックでも動く）。"""
    wb = _load(path)
    try:
        ws = wb[sheet]
        if header_row is None:
            header_row = _guess(ws, 20)
        last_row = ws.max_row or header_row
        last_col = ws.max_column or 1
        if max_rows is not None:
            last_row = min(last_row, header_row + max(0, max_rows))
        last_row = max(last_row, header_row)

        grid: list[list] = [
            list(r)
            for r in ws.iter_rows(min_row=header_row, max_row=last_row,
                                  min_col=1, max_col=last_col, values_only=True)
        ]
        while len(grid) < last_row - header_row + 1:
            grid.append([None] * last_col)
        # 結合セル: 左上の値を範囲のすべてのセルへ
        for mr in ws.merged_cells.ranges:
            if mr.max_row < header_row or mr.min_row > last_row:
                continue
            top = ws.cell(row=mr.min_row, column=mr.min_col).value
            if top is None:
                continue
            for rr in range(max(mr.min_row, header_row), min(mr.max_row, last_row) + 1):
                line = grid[rr - header_row]
                for cc in range(mr.min_col, min(mr.max_col, last_col) + 1):
                    line[cc - 1] = top

        text = [[_fmt(v) for v in line] for line in grid]
        header_cells = text[0]
        data = text[1:]
        while data and not any(s != "" for s in data[-1]):
            data.pop()  # 末尾の空行は落とす
        used = 0
        for i, s in enumerate(header_cells, start=1):
            if s != "":
                used = max(used, i)
        for line in data:
            for i in range(len(line), 0, -1):
                if line[i - 1] != "":
                    used = max(used, i)
                    break

        hcols = _hidden_cols(ws)
        columns = [
            Column(get_column_letter(i), i, header_cells[i - 1], i in hcols)
            for i in range(1, used + 1)
        ]
        rows: list[Row] = []
        for k, line in enumerate(data):
            r = header_row + 1 + k
            dim = ws.row_dimensions.get(r) if hasattr(ws.row_dimensions, "get") else None
            hidden = bool(dim.hidden) if dim is not None else False
            rows.append(Row(r, hidden, {c.letter: line[c.index - 1] for c in columns}))
        return Table(sheet, header_row, columns, rows)
    finally:
        wb.close()


# ---- 速い経路: zip の XML を直接読む／読み取り専用で必要な行だけ流す ----

_NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _sheet_entries(zf: zipfile.ZipFile) -> list[tuple[str, bool, str]]:
    """(シート名, 非表示か, zip 内のシート XML のパス) をブックの順に返す。"""
    wbx = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels.iter(_NS_PKG_REL + "Relationship")}
    out = []
    for sh in wbx.iter(_NS_MAIN + "sheet"):
        t = target[sh.get(_NS_REL + "id")]
        path = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join("xl", t))
        out.append((sh.get("name"), (sh.get("state") or "visible") != "visible", path))
    return out


_DIM = re.compile(rb'<dimension\s+ref="([^"]+)"')


def list_sheets(path) -> list[SheetInfo]:
    """zip の workbook.xml と各シートの <dimension> だけで返す（ブックを読み込まない）。"""
    try:
        res = []
        with zipfile.ZipFile(path) as zf:
            for name, hidden, p in _sheet_entries(zf):
                with zf.open(p) as f:
                    head = f.read(16384)
                m = _DIM.search(head)
                if not m:
                    raise ValueError(f"dimension が無い: {name}")
                _, _, max_col, max_row = range_boundaries(m.group(1).decode("ascii"))
                res.append(SheetInfo(name, max_row or 1, max_col or 1, hidden))
        return res
    except Exception as e:  # noqa: BLE001 - 縮退して全部読む
        _log.warning("xlsx_read.list_sheets: zip の直接読みに失敗、全読みへ縮退: %r", e)
        return _list_sheets_full(path)


_ROW_HIDDEN = re.compile(rb'<row(?=\s)[^>]*\shidden="(?:1|true)"[^>]*>')
_ATTR_R = re.compile(rb'\sr="(\d+)"')
_COL_TAG = re.compile(rb"<col\s[^>]*>")
_MERGE = re.compile(rb'<mergeCell\s+ref="([^"]+)"')


def _attr(tag: bytes, name: bytes) -> bytes | None:
    m = re.search(rb'\s' + name + rb'="([^"]*)"', tag)
    return m.group(1) if m else None


def _sheet_xml_facts(xml: bytes):
    hidden_rows = {int(_ATTR_R.search(m.group(0)).group(1)) for m in _ROW_HIDDEN.finditer(xml)
                   if _ATTR_R.search(m.group(0))}
    hidden_cols: set[int] = set()
    for m in _COL_TAG.finditer(xml):
        tag = m.group(0)
        if _attr(tag, b"hidden") in (b"1", b"true"):
            lo, hi = int(_attr(tag, b"min") or 0), int(_attr(tag, b"max") or 0)
            if lo:
                hidden_cols.update(range(lo, min(hi or lo, lo + 20000) + 1))
    merges = [range_boundaries(m.group(1).decode("ascii")) for m in _MERGE.finditer(xml)]
    return hidden_rows, hidden_cols, merges


def _read_table_fast(path, sheet: str, header_row: int | None, max_rows: int | None) -> Table:
    with zipfile.ZipFile(path) as zf:
        entries = {n: p for n, _h, p in _sheet_entries(zf)}
        if sheet not in entries:
            raise KeyError(sheet)
        hidden_rows, hidden_cols, merges = _sheet_xml_facts(zf.read(entries[sheet]))
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet]
        if header_row is None:
            header_row = _guess(ws, 20)
        ws.reset_dimensions()
        last_row = header_row + max(0, max_rows) if max_rows is not None else None
        # 見出しの行より上から始まる結合が見出し以降に掛かるとき、その左上の値も要る
        start = header_row
        for c1, r1, c2, r2 in merges:
            if r1 < header_row <= r2:
                start = min(start, r1)
        grid: list[list] = []
        for line in ws.iter_rows(min_row=start, max_row=last_row, values_only=True):
            grid.append(list(line))
        width = max([len(g) for g in grid] + [1])
        end = start + len(grid) - 1
        for c1, r1, c2, r2 in merges:
            if r2 < header_row or r1 > end:
                continue
            top = grid[r1 - start][c1 - 1] if r1 >= start and c1 - 1 < len(grid[r1 - start]) else None
            if top is None:
                continue
            for rr in range(max(r1, header_row), min(r2, end) + 1):
                line = grid[rr - start]
                if len(line) < width:
                    line.extend([None] * (width - len(line)))
                for cc in range(c1, min(c2, width) + 1):
                    line[cc - 1] = top
        text = []
        for line in grid[header_row - start:]:
            t = [_fmt(v) for v in line]
            t.extend([""] * (width - len(t)))
            text.append(t)
        if not text:
            text = [[""] * width]
        header_cells, data = text[0], text[1:]
        while data and not any(s != "" for s in data[-1]):
            data.pop()
        used = max([i for i, s in enumerate(header_cells, 1) if s != ""] or [0])
        for line in data:
            for i in range(len(line), 0, -1):
                if line[i - 1] != "":
                    used = max(used, i)
                    break
        columns = [Column(get_column_letter(i), i, header_cells[i - 1], i in hidden_cols)
                   for i in range(1, used + 1)]
        rows = [Row(header_row + 1 + k, (header_row + 1 + k) in hidden_rows,
                    {c.letter: line[c.index - 1] for c in columns})
                for k, line in enumerate(data)]
        return Table(sheet, header_row, columns, rows)
    finally:
        wb.close()


def _attach_formulas(t: Table, path) -> None:
    """表の行・列にある式の文字を `Row.formulas` へ、計算済みの値が無い式のセルを `Table.uncomputed` へ入れる。
    共有数式の子は親の式を移して出す。"""
    from openpyxl.formula.translate import Translator

    rows = {r.r: r for r in t.rows}
    cols = {c.letter for c in t.columns}
    with zipfile.ZipFile(path) as zf:
        entries = {n: p for n, _h, p in _sheet_entries(zf)}
        if t.sheet not in entries:
            raise KeyError(t.sheet)
        shared: dict[str, tuple[str, str]] = {}
        unc: list[str] = []
        with zf.open(entries[t.sheet]) as f:
            for _ev, el in ET.iterparse(f, events=("end",)):
                if el.tag != _NS_MAIN + "c":
                    continue
                ref = el.get("r") or ""
                fe = el.find(_NS_MAIN + "f")
                if fe is not None:
                    text = fe.text or ""
                    if fe.get("t") == "shared":
                        si = fe.get("si") or ""
                        if text:
                            shared[si] = (ref, text)
                        elif si in shared:
                            org, otext = shared[si]
                            text = Translator("=" + otext, origin=org).translate_formula(ref)[1:]
                    m = re.match(r"([A-Z]+)(\d+)$", ref)
                    if m and text and int(m.group(2)) in rows and m.group(1) in cols:
                        rows[int(m.group(2))].formulas[m.group(1)] = "=" + text
                        ve = el.find(_NS_MAIN + "v")
                        if ve is None or not (ve.text or ""):
                            unc.append(ref)
                el.clear()
    t.uncomputed = unc


def read_table(path, sheet: str, header_row: int | None = None, max_rows: int | None = None,
               formulas: bool = False) -> Table:
    """表を読む。読み取り専用で必要な行だけ流し、非表示・結合は XML から取る。
    失敗したら全読みの経路へ縮退する（警告ログ）。
    `formulas=True` なら式の文字も `Row.formulas` に入れ、計算済みの値が無い式のセルを `Table.uncomputed` に入れる
    （式の取得に失敗したら式なしの表を返す・警告ログ）。"""
    try:
        t = _read_table_fast(path, sheet, header_row, max_rows)
    except KeyError:
        raise
    except Exception as e:  # noqa: BLE001
        _log.warning("xlsx_read.read_table: 速い経路に失敗、全読みへ縮退: %r", e)
        t = _read_table_full(path, sheet, header_row, max_rows)
    if formulas:
        try:
            _attach_formulas(t, path)
        except Exception as e:  # noqa: BLE001
            for r in t.rows:
                r.formulas = {}
            t.uncomputed = []
            _log.warning("xlsx_read.read_table: 式の取得に失敗、式なしの表へ縮退: %r", e)
    return t
