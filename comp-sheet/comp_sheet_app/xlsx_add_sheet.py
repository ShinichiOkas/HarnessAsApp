"""人が開いたブックに、新しいシートの部品だけを末尾へ足す（`xlsx_write` の延長）。

- 書き換えるのは `xl/workbook.xml`（<sheet> を足す）・`xl/_rels/workbook.xml.rels`・`[Content_Types].xml` と、
  足すシートの XML だけ。ほかの zip の部品（元のシート・styles・sharedStrings・calcChain など）は中身をそのまま写す。
  openpyxl で読んで保存し直さない。`docProps/app.xml` のシート名の一覧は直さない（Excel は照らさずに開く）。
- 同じ名前（大小文字違いを含む）のシートは上書きしない。末尾に足すので definedName の localSheetId はずれない。
  例外は呼び手が `replace`（名前 → 前に足したときの部品の指紋）で渡したシートだけで、名前が字まで同じ・指紋が同じ・
  部品に rels が無いときに、そのシートの XML の部品だけを書き直す。
- 値の種類は元のシートから写す: 表の行・列に元の位置の印（`row["src"]`・`column["src"]`）があり、値が元のセルと同じなら
  元の型のまま書く（日付は元の通し番号と元の日付の表示形式の番号を使い回す＝styles は変えない。文字は文字のまま）。
  印が無い・値が変わったセルは数値に見える文字は数値・"=" は式。日付のほかの書式は写さない。
- 複数のシートは 1 回の置き換えで足す（全部足せるか、1 つも足さないか）。Excel が開いていれば `BookLocked`。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import logging
import os
import re
import shutil
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from openpyxl import load_workbook

from . import xlsx_read
from . import xlsx_write as W

log = logging.getLogger("comp_sheet.xlsx_add_sheet")

NAME_MAX = 31
_BAD_NAME_CHARS = "[]:*?/\\"
_SHEET_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
_R_URI = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class SheetRefused(ValueError):
    """シートを足せない（名前・ブックの形）。ブックは変わらない。文は人に見せる。"""


# ---------------------------------------------------------------- 名前
def sheet_names(path) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        wb = ET.fromstring(zf.read(W._WORKBOOK))
    return [s.get("name") or "" for s in wb.iter(W._NS + "sheet")]


def _rels_of(part: str) -> str:
    folder, _, base = part.rpartition("/")
    return f"{folder}/_rels/{base}.rels"


def part_digest(path, sheet: str) -> str:
    """シートの XML の部品の指紋。シートが無い・部品に図や注釈などの結び付き（rels）が付いていれば ""。"""
    try:
        with zipfile.ZipFile(path) as zf:
            part = {n: p for n, _h, p in xlsx_read._sheet_entries(zf)}.get(sheet)
            if part is None or _rels_of(part) in zf.namelist():
                return ""
            return hashlib.sha256(zf.read(part)).hexdigest()
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as e:
        log.warning("sheet part of %s!%s not read: %r", Path(path).name, sheet, e)
        return ""


def sheet_digest(path, sheet: str) -> str:
    """シートの XML の部品のバイトの指紋（前後で同じかの確かめ用。結び付きの有無は問わない）。読めなければ ""。"""
    try:
        with zipfile.ZipFile(path) as zf:
            part = {n: p for n, _h, p in xlsx_read._sheet_entries(zf)}.get(sheet)
            return "" if part is None else hashlib.sha256(zf.read(part)).hexdigest()
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as e:
        log.warning("sheet part of %s!%s not read: %r", Path(path).name, sheet, e)
        return ""


def _safe_name(name: str) -> str:
    out = "".join("_" if ch in _BAD_NAME_CHARS or ord(ch) < 32 else ch for ch in name)
    return out.strip().strip("'").strip()


def free_name(base: str, existing: list[str], suffix: str = "") -> str:
    """`base + suffix` を使える名前にする（31 字に収め、あれば「 (2)」…）。"""
    taken = {n.casefold() for n in existing}
    base = _safe_name(base) or "表"
    n = 1
    while True:
        tail = suffix + ("" if n == 1 else f" ({n})")
        name = base[: NAME_MAX - len(tail)].rstrip(" '") + tail
        if name.casefold() not in taken and name.casefold() != "history":
            return name
        n += 1


def name_problem(name: str, existing: list[str], replaceable: Any = ()) -> str:
    """使えない理由と代わりの手（使える名前なら ""）。`replaceable` にある名前は、字まで同じシートがあっても使える。"""
    bad = ""
    if not name.strip():
        bad = "シート名が空です"
    elif len(name) > NAME_MAX:
        bad = f"シート名「{name}」は {len(name)} 字で長すぎます（Excel は {NAME_MAX} 字まで）"
    elif any(ch in _BAD_NAME_CHARS or ord(ch) < 32 for ch in name):
        bad = f"シート名「{name}」に使えない字があります（{' '.join(_BAD_NAME_CHARS)} と改行は使えません）"
    elif name.startswith("'") or name.endswith("'"):
        bad = f"シート名「{name}」は ' で始めたり終えたりできません"
    elif name.casefold() == "history":
        bad = f"シート名「{name}」は Excel が使う名前です"
    elif name.casefold() in {n.casefold() for n in existing if not (n == name and n in replaceable)}:
        bad = f"同じ名前のシート「{name}」がもうあります（上書きしません）"
    if not bad:
        return ""
    return f"{bad}。別の名前なら足せます（例「{free_name(name, existing)}」）"


# ---------------------------------------------------------------- 元のシートのセル（型を写す元）
def _source_cells(path, sheet: str) -> dict[str, tuple[str, str, str | None, str]]:
    """番地 → (種類 "date"/"n"/"b"/"s", 書く中身, 表示形式の番号（日付だけ）, アプリの読み口が出す文字)。"""
    raw: dict[str, tuple[str | None, str | None, str | None]] = {}
    with zipfile.ZipFile(path) as zf:
        entries = {n: p for n, _h, p in xlsx_read._sheet_entries(zf)}
        with zf.open(entries[sheet]) as f:
            for _ev, el in ET.iterparse(f, events=("end",)):
                if el.tag == W._NS + "c":
                    ve = el.find(W._NS + "v")
                    raw[el.get("r") or ""] = (el.get("s"), el.get("t"), None if ve is None else ve.text)
                    el.clear()
    out: dict[str, tuple[str, str, str | None, str]] = {}
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet]
        ws.reset_dimensions()
        for line in ws.iter_rows():
            for cell in line:
                v = cell.value
                if v is None:
                    continue
                ref = cell.coordinate
                style, kind, stored = raw.get(ref, (None, None, None))
                text = xlsx_read._fmt(v)
                if isinstance(v, (_dt.datetime, _dt.date, _dt.time, _dt.timedelta)):
                    if stored is not None and kind in (None, "n"):
                        out[ref] = ("date", stored, style, text)
                elif isinstance(v, bool):
                    out[ref] = ("b", "1" if v else "0", None, text)
                elif isinstance(v, (int, float)):
                    out[ref] = ("n", stored or W._num_text(v), None, text)
                else:
                    out[ref] = ("s", str(v), None, text)
    finally:
        wb.close()
    return out


# ---------------------------------------------------------------- シートの XML
def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text.split("\n")[0])


def _sheet_xml(table: dict[str, Any], cells: dict, by_text: dict) -> tuple[str, list[str]]:
    """(シートの XML, 式で書いた番地)。"""
    hr = int(table.get("header_row") or 1)
    cols = {str(c["letter"]): c for c in table.get("columns") or []}
    grid: dict[int, dict[int, str]] = {}
    widths: dict[int, int] = {}
    formulas: list[str] = []

    def put(r: int, letter: str, xml: str, text: str) -> None:
        n = W._col_num(letter)
        grid.setdefault(r, {})[n] = xml
        widths[n] = max(widths.get(n, 0), _width(text))

    for letter, c in cols.items():
        h = str(c.get("header") or "")
        if h:
            put(hr, letter, W._cell_xml(f"{letter}{hr}", None, ("s", h)), h)
    for row in table.get("rows") or []:
        r = int(row["r"])
        for letter, v in (row.get("c") or {}).items():
            text = "" if v is None else str(v)
            if text == "":
                continue
            ref = f"{letter}{r}"
            src_col = (cols.get(letter) or {}).get("src")
            hit = cells.get(f"{src_col}{row['src']}") if src_col and row.get("src") else None
            if hit is None or hit[3] != text:
                hit = by_text.get((src_col, text)) if src_col else None
            if hit is not None:
                kind, payload, style, _t = hit
                if kind == "date":
                    xml = W._cell_xml(ref, style, ("n", payload))
                else:
                    xml = W._cell_xml(ref, None, (kind, payload))
            else:
                val = W._normalize(text, True, True)
                if val[0] == "f":
                    formulas.append(ref)
                xml = W._cell_xml(ref, None, val)
            put(r, letter, xml, text)

    body = "".join(f'<row r="{r}">{"".join(grid[r][n] for n in sorted(grid[r]))}</row>' for r in sorted(grid))
    last_col = max(widths, default=1)
    last_row = max(grid, default=1)
    colxml = "".join(f'<col min="{n}" max="{n}" width="{min(max(w + 3, 9), 60)}" customWidth="1"/>'
                     for n, w in sorted(widths.items()))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
           f'<worksheet xmlns="{W._NS[1:-1]}">'
           f'<dimension ref="A1:{W._col_name(last_col)}{last_row}"/>'
           + (f"<cols>{colxml}</cols>" if colxml else "")
           + f"<sheetData>{body}</sheetData></worksheet>")
    return xml, formulas


# ---------------------------------------------------------------- 足す
def add_sheets(path, tables: list[dict[str, Any]], source_sheet: str = "",
               replace: dict[str, str] | None = None) -> list[str]:
    """`tables`（table_ops の表の形: sheet・header_row・columns・rows）を新しいシートとして末尾へ足す。返りは足した名前。

    `source_sheet` は値の型を写す元のシート。`replace` は書き直してよいシート（名前 → `part_digest`。元のシートは除く）。
    足せないときは `SheetRefused`、Excel が開いていれば `BookLocked`（どちらもブックは 1 バイトも変わらない）。"""
    p = Path(path)
    if not tables:
        return []
    names = [str(t.get("sheet") or "") for t in tables]
    have = sheet_names(p)
    own = {n: d for n, d in (replace or {}).items() if n != source_sheet and n in have}
    for i, name in enumerate(names):
        why = name_problem(name, have, own) or (name_problem(name, names[:i]) if names[:i] else "")
        if why:
            raise SheetRefused(why)
    if W.is_locked(p):
        raise W.BookLocked(f"{p.name} は Excel などが開いている")

    cells: dict = {}
    if source_sheet:
        try:
            cells = _source_cells(p, source_sheet)
        except Exception as e:  # noqa: BLE001 — 縮退: 型が写せなくても値は書ける
            log.warning("add sheet: source cell types of %s!%s not read; dates become text: %r", p.name, source_sheet, e)
    by_text: dict = {}
    for ref, hit in cells.items():
        by_text.setdefault((re.match(r"[A-Z]+", ref).group(0), hit[3]), hit)

    fd, tmp_name = tempfile.mkstemp(prefix=p.stem + ".", suffix=".tmp", dir=str(p.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(p) as zi:
            wb = zi.read(W._WORKBOOK).decode("utf-8")
            rels = zi.read(W._WORKBOOK_RELS).decode("utf-8")
            types = zi.read(W._CONTENT_TYPES).decode("utf-8")
            # r の名前空間は根でなく各 <sheet> に宣言する書き手がある（openpyxl）。根に無ければ足す要素の側で宣言する
            root_tag = re.search(r"<(?:[\w.-]+:)?workbook [^>]*>", wb)
            declared = re.search(r'xmlns:([\w.-]+)="' + re.escape(_R_URI) + '"', root_tag.group(0) if root_tag else "")
            prefix, own_ns = (declared.group(1), "") if declared else ("r", f' xmlns:r="{_R_URI}"')
            if "</sheets>" not in wb or "</Relationships>" not in rels or "</Types>" not in types:
                raise SheetRefused(f"{p.name} は中の形がふつうと違うので、シートを足せません"
                                   "（新しいブックに作るなら create_table から）")
            sheet_id = max((int(s.get("sheetId") or 0) for s in ET.fromstring(wb.encode("utf-8")).iter(W._NS + "sheet")),
                           default=0)
            ids = set(re.findall(r'\bId="([^"]+)"', rels))
            used = {n.casefold() for n in zi.namelist()}
            entries = {n: part for n, _h, part in xlsx_read._sheet_entries(zi)}
            rewritten: dict[str, bytes] = {}
            new_parts: list[tuple[str, bytes]] = []
            any_formula = False
            rid_n = part_n = 0
            for name, table in zip(names, tables):
                if name in own:
                    old = entries[name]
                    if _rels_of(old) in zi.namelist() or hashlib.sha256(zi.read(old)).hexdigest() != own[name]:
                        raise SheetRefused(f"シート「{name}」は足した後に変わっています（上書きしません）。"
                                           f"別の名前なら足せます（例「{free_name(name, have + names)}」）")
                    xml, formulas = _sheet_xml(table, cells, by_text)
                    any_formula = any_formula or bool(formulas)
                    rewritten[old] = xml.encode("utf-8")
                    continue
                rid_n += 1
                while f"rIdCS{rid_n}" in ids:
                    rid_n += 1
                part_n += 1
                while f"xl/worksheets/sheet{part_n}.xml" in used:
                    part_n += 1
                part = f"xl/worksheets/sheet{part_n}.xml"
                sheet_id += 1
                xml, formulas = _sheet_xml(table, cells, by_text)
                any_formula = any_formula or bool(formulas)
                new_parts.append((part, xml.encode("utf-8")))
                entry = f'<sheet{own_ns} name={quoteattr(name)} sheetId="{sheet_id}" {prefix}:id="rIdCS{rid_n}"/>'
                wb = wb.replace("</sheets>", entry + "</sheets>", 1)
                rels = rels.replace("</Relationships>",
                                    f'<Relationship Id="rIdCS{rid_n}" Type="{_REL_TYPE}" Target="/{part}"/></Relationships>')
                types = types.replace("</Types>", f'<Override PartName="/{part}" ContentType="{_SHEET_TYPE}"/></Types>')
            wb_bytes = wb.encode("utf-8")
            if any_formula:
                wb_bytes = W._set_full_calc_on_load(wb_bytes)
            changed = {W._WORKBOOK: wb_bytes, W._WORKBOOK_RELS: rels.encode("utf-8"),
                       W._CONTENT_TYPES: types.encode("utf-8"), **rewritten}

            with zipfile.ZipFile(tmp, "w") as zo:
                for info in zi.infolist():
                    data = changed[info.filename] if info.filename in changed else zi.read(info.filename)
                    ni = zipfile.ZipInfo(info.filename, info.date_time)
                    ni.compress_type = info.compress_type
                    ni.external_attr = info.external_attr
                    ni.create_system = info.create_system
                    ni.flag_bits = info.flag_bits & 0x800
                    zo.writestr(ni, data)
                for part, data in new_parts:
                    zo.writestr(part, data, compress_type=zipfile.ZIP_DEFLATED)
        try:
            shutil.copymode(p, tmp)
        except OSError:
            pass
        try:
            os.replace(tmp, p)
        except PermissionError as e:
            raise W.BookLocked(f"{p.name} を置き換えられない（Excel などが開いている）") from e
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                log.warning("一時ファイルを消せなかった: %s", tmp)
    log.info("added %d sheet(s) to %s: %s (rewritten: %s)", len(names), p.name, ", ".join(names),
             ", ".join(n for n in names if n in own) or "-")
    return names
