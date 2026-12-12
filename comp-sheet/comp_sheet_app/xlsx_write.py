"""ブックへの書き戻し: 対象のシートの XML の、対象のセルだけを書き換える。

- openpyxl で読んで保存し直すとブックが壊れる（数式の計算済みの値が消える・ほかの部品も変わる）ので使わない。
- 対象のシートの XML を文字列のまま開き、対象の `<c>` だけを `t="inlineStr"` に差し替える（ElementTree で書き直さない）。
- 書き換えるのは「対象のシートの XML」と、数式のセルを潰したときの `xl/calcChain.xml`（とその参照）だけ。
  ほかの zip の部品は中身をそのまま写す（順・日付・圧縮方式も保つ）。
- 一時ファイルに作ってから `os.replace`（途中で落ちても元が残る）。Excel が開いていれば `BookLocked`。
- 値の種類: 文字＝inlineStr／数値＝`<v>`／真偽＝`t="b"`／式＝`<f>`（計算済みの値は書かない＝Excel が開くまで無い）。
  式を書いたときだけ workbook.xml に `fullCalcOnLoad="1"` を足す（ほかの部品は変えない）。
- 依存は標準ライブラリだけ。
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

log = logging.getLogger("comp_sheet.xlsx_write")

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

_WORKBOOK = "xl/workbook.xml"
_WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
_CALC_CHAIN = "xl/calcChain.xml"
_CONTENT_TYPES = "[Content_Types].xml"


class BookLocked(Exception):
    """Excel などがブックを開いている（書けない）。"""


class SheetNotFound(Exception):
    """指定した名前のシートが無い。"""


# ---------------------------------------------------------------- 列と参照
def _col_name(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _col_num(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


_REF_RE = re.compile(r"^([A-Za-z]{1,3})([1-9][0-9]*)$")


def _parse_ref(ref: str) -> tuple[int, int]:
    m = _REF_RE.match(ref)
    if not m:
        raise ValueError(f"セル参照が読めない: {ref!r}")
    return int(m.group(2)), _col_num(m.group(1).upper())


# ---------------------------------------------------------------- 錠
def _lock_candidates(path: Path) -> list[Path]:
    """Excel の持ち主ファイル（`~$名前`）の候補。長い名前は先頭が削られる。"""
    name = path.name
    out = [path.with_name("~$" + name)]
    if len(path.stem) >= 8:
        out.append(path.with_name("~$" + name[1:]))
        out.append(path.with_name("~$" + name[2:]))
    return out


def is_locked(path) -> bool:
    """同じフォルダに `~$<名前>` がある、または書き込みで開けない（Windows で Excel が握っている）。"""
    p = Path(path)
    for c in _lock_candidates(p):
        if c.exists():
            return True
    try:
        with open(p, "r+b"):
            pass
    except PermissionError:
        return True
    except OSError:
        # 無い・読めないは「錠」ではない。書くときに本当の失敗として出る。
        return False
    return False


# ---------------------------------------------------------------- シートの引き当て
def _find_sheet(zi: zipfile.ZipFile, sheet: str) -> tuple[str, str]:
    """(シートの XML のパス, sheetId)。"""
    wb = ET.fromstring(zi.read(_WORKBOOK))
    sheets = [(s.get("name") or "", s.get("sheetId") or "", s.get(_NS_R + "id") or "")
              for s in wb.iter(_NS + "sheet")]
    hit = next((s for s in sheets if s[0] == sheet), None)
    if hit is None:
        hit = next((s for s in sheets if s[0].casefold() == sheet.casefold()), None)
    if hit is None:
        raise SheetNotFound(f"シート {sheet!r} が無い（あるのは {[s[0] for s in sheets]}）")
    rels = ET.fromstring(zi.read(_WORKBOOK_RELS))
    target = None
    for r in rels.iter(_NS_REL + "Relationship"):
        if r.get("Id") == hit[2]:
            target = r.get("Target")
            break
    if not target:
        raise SheetNotFound(f"シート {sheet!r} の XML への関連が引けない")
    part = target[1:] if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
    return part, hit[1]


# ---------------------------------------------------------------- セルの XML
_BAD_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


_NUM_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$")

# 正規化した値: (種類, 中身)。種類は "s"=文字・"n"=数値・"b"=真偽・"f"=式・""=空
_Val = tuple[str, str]


def _num_text(x: int | float) -> str:
    if isinstance(x, int):
        return str(x)
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError(f"数値にできない値: {x!r}")
    return repr(x)


def _normalize(v, formulas: bool, numbers: bool) -> _Val:
    """書く値を (種類, 中身) にする。文字を式・数値に読むのは引数で選んだときだけ。"""
    if v is None or v == "":
        return ("", "")
    if isinstance(v, bool):
        return ("b", "1" if v else "0")
    if isinstance(v, (int, float)):
        return ("n", _num_text(v))
    v = str(v)
    if formulas and v.startswith("=") and len(v) > 1:
        return ("f", v[1:])
    if numbers and len(v) <= 15 and _NUM_RE.match(v):
        # 先頭が 0 の整数（"007"）は _NUM_RE が通さない＝文字のまま。
        try:
            return ("n", _num_text(float(v) if re.search(r"[.eE]", v) else int(v)))
        except ValueError:
            pass  # 1e999 など＝文字のまま
    return ("s", v)


def _clean(v: str) -> str:
    return _BAD_CHARS.sub("", v).replace("\r\n", "\n").replace("\r", "\n")


def _cell_xml(ref: str, style: str | None, val: _Val) -> str:
    s = f' s="{style}"' if style is not None else ""
    kind, v = val
    if kind == "":
        return f'<c r="{ref}"{s}/>'
    if kind == "n":
        return f'<c r="{ref}"{s}><v>{v}</v></c>'
    if kind == "b":
        return f'<c r="{ref}"{s} t="b"><v>{v}</v></c>'
    if kind == "f":
        return f'<c r="{ref}"{s}><f>{escape(_clean(v))}</f></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{escape(_clean(v))}</t></is></c>'


_CELL_RE = re.compile(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", re.S)
_ROW_RE = re.compile(r"<row\b[^>]*?(?:/>|>.*?</row>)", re.S)
_ATTR_R = re.compile(r'\br="([A-Z]+)(\d+)"')
_ATTR_S = re.compile(r'\bs="(\d+)"')


def _patch_row(row_xml: str, r: int, values: dict[int, _Val], formula_hits: list[tuple[int, str]]) -> str:
    m = re.match(r"(<row\b[^>]*?)(/>|>(.*)</row>)\Z", row_xml, re.S)
    head, body = m.group(1), (m.group(3) or "")
    cells: dict[int, str] = {}
    for cm in _CELL_RE.finditer(body):
        rm = _ATTR_R.search(cm.group(1))
        cells[_col_num(rm.group(1))] = cm.group(0)
    for cn, v in values.items():
        style = None
        old = cells.get(cn)
        if old is not None:
            om = _CELL_RE.match(old)
            sm = _ATTR_S.search(om.group(1))
            style = sm.group(1) if sm else None
            inner = om.group(2) or ""
            if re.search(r"<f\b", inner):
                if re.search(r'<f\b[^>]*\bt="shared"[^>]*\bref=', inner):
                    raise ValueError(
                        f"{_col_name(cn)}{r} は共有数式の親セルで、上書きすると子の数式が壊れる")
                if v[0] != "f":  # 式のままなら calcChain の項目は要る
                    formula_hits.append((r, _col_name(cn) + str(r)))
        cells[cn] = _cell_xml(f"{_col_name(cn)}{r}", style, v)
    new = "".join(cells[k] for k in sorted(cells))
    mx = max(cells)
    sp = re.search(r'\bspans="(\d+):(\d+)"', head)
    if sp and (int(sp.group(2)) < mx or int(sp.group(1)) > min(cells)):
        head = head.replace(sp.group(0), f'spans="{min(int(sp.group(1)), min(cells))}:{max(int(sp.group(2)), mx)}"')
    return f"{head}>{new}</row>"


def _patch_sheet(xml: str, cellmap: dict[tuple[int, int], _Val]) -> tuple[str, list[str]]:
    """cellmap: {(行, 列): (種類, 中身)}。(新しい XML, 潰した数式のセルの参照)。"""
    byrow: dict[int, dict[int, _Val]] = {}
    for (r, c), v in cellmap.items():
        byrow.setdefault(r, {})[c] = v
    hits: list[tuple[int, str]] = []

    sd = re.search(r"<sheetData\b[^>]*?(/>|>(.*?)</sheetData>)", xml, re.S)
    if not sd:
        raise ValueError("sheetData が見つからない（接頭辞つきの XML は未対応）")
    data = sd.group(2) or ""

    def newrow(r: int) -> str:
        return _patch_row(f'<row r="{r}"/>', r, byrow[r], hits)

    pieces: list[str] = []
    pos = 0
    pending = sorted(byrow)
    for rm in _ROW_RE.finditer(data):
        rn = int(re.search(r'\br="(\d+)"', rm.group(0)).group(1))
        pieces.append(data[pos:rm.start()])
        while pending and pending[0] < rn:
            pieces.append(newrow(pending.pop(0)))
        if rn in byrow:
            pieces.append(_patch_row(rm.group(0), rn, byrow[rn], hits))
            pending = [p for p in pending if p != rn]
        else:
            pieces.append(rm.group(0))
        pos = rm.end()
    pieces.append(data[pos:])
    for r in pending:
        pieces.append(newrow(r))
    head = re.match(r"<sheetData\b[^>]*?(?=/?>)", sd.group(0)).group(0)
    out = xml[:sd.start()] + head + ">" + "".join(pieces) + "</sheetData>" + xml[sd.end():]

    mr = max(r for r, _ in cellmap)
    mc = max(c for _, c in cellmap)
    lr = min(r for r, _ in cellmap)
    lc = min(c for _, c in cellmap)
    dm = re.search(r'<dimension ref="([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?"', out)
    if dm:
        c1, r1 = _col_num(dm.group(1)), int(dm.group(2))
        c2 = _col_num(dm.group(3) or dm.group(1))
        r2 = int(dm.group(4) or dm.group(2))
        if mr > r2 or mc > c2 or lr < r1 or lc < c1:
            nd = f'<dimension ref="{_col_name(min(c1, lc))}{min(r1, lr)}:{_col_name(max(c2, mc))}{max(r2, mr)}"'
            out = out.replace(dm.group(0), nd, 1)
    return out, [ref for _, ref in hits]


# ---------------------------------------------------------------- calcChain
_CC_ENTRY = re.compile(r"<c\b([^>]*?)/>")


def _patch_calc_chain(text: str, sheet_id: str, refs: set[str]) -> tuple[str, int, int]:
    """(新しい XML, 消した数, 残った数)。`i` を省いた項目は直前の `i` を引くので、消したあとも意味を保つ。"""
    out: list[str] = []
    pos = 0
    cur_i: str | None = None
    prev_kept_i: str | None = None
    removed = kept = 0
    for m in _CC_ENTRY.finditer(text):
        attrs = m.group(1)
        rm = re.search(r'\br="([A-Za-z]+\d+)"', attrs)
        im = re.search(r'\bi="(\d+)"', attrs)
        if im:
            cur_i = im.group(1)
        out.append(text[pos:m.start()])
        pos = m.end()
        if rm and cur_i == sheet_id and rm.group(1).upper() in refs:
            removed += 1
            continue
        if not im and cur_i is not None and cur_i != prev_kept_i:
            attrs = attrs + f' i="{cur_i}"'
        prev_kept_i = cur_i
        kept += 1
        out.append(f"<c{attrs}/>")
    out.append(text[pos:])
    return "".join(out), removed, kept


def _drop_calc_chain_refs(name: str, data: bytes) -> bytes:
    s = data.decode("utf-8")
    if name == _WORKBOOK_RELS:
        s = re.sub(r'<Relationship\b[^>]*Target="(?:/xl/|/)?(?:xl/)?calcChain\.xml"[^>]*/>', "", s)
    elif name == _CONTENT_TYPES:
        s = re.sub(r'<Override\b[^>]*PartName="/xl/calcChain\.xml"[^>]*/>', "", s)
    return s.encode("utf-8")


# ---------------------------------------------------------------- 書き戻し
class WriteResult(int):
    """書いたセルの数（int として使える）。`formulas` は式で書いたセル（大文字の参照）。
    式の計算済みの値は Excel が開いて保存するまで無いので `uncomputed` で知らせる。"""

    formulas: list[str]
    uncomputed: bool

    def __new__(cls, n: int, formulas: list[str]):
        o = super().__new__(cls, n)
        o.formulas = formulas
        o.uncomputed = bool(formulas)
        return o


def _set_full_calc_on_load(data: bytes) -> bytes:
    """workbook.xml の calcPr に fullCalcOnLoad="1"（無ければ置く）。Excel が開いたとき計算し直す。"""
    s = data.decode("utf-8")
    m = re.search(r"<calcPr\b([^>]*?)(/?)>", s)
    if m:
        attrs = re.sub(r'\sfullCalcOnLoad="[^"]*"', "", m.group(1))
        s = s[:m.start()] + f'<calcPr{attrs} fullCalcOnLoad="1"{m.group(2)}>' + s[m.end():]
    else:
        tail = re.search(r"<(?:oleSize|customWorkbookViews|pivotCaches|smartTagPr|smartTagTypes|webPublishing|"
                         r"fileRecoveryPr|webPublishObjects|extLst)\b|</workbook>", s)
        if not tail:
            log.warning("workbook.xml に calcPr を置く場所が無い（fullCalcOnLoad を付けられない）")
            return data
        s = s[:tail.start()] + '<calcPr fullCalcOnLoad="1"/>' + s[tail.start():]
    return s.encode("utf-8")


def write_cells(path, sheet: str, cells: dict, *, formulas: bool = False, numbers: bool = False) -> WriteResult:
    """`cells`（{"G12": 値, …}）をシートへ書く。書いたセルの数（`WriteResult`）を返す。値が "" か None ならそのセルを空にする。

    値の種類: 文字＝inlineStr（既定）／int・float＝数値／bool＝真偽。
    `formulas=True` なら "=" で始まる文字（"=" だけは除く）を式（`<f>`）で書く。計算済みの値は書かない
    （Excel が開くまで無い）ので、返りの `uncomputed` が True になる。
    `numbers=True` なら数値に見える文字（"12"・"3.5"・"1e3"。先頭が 0 の整数は除く）を数値で書く。
    NaN・無限大は `ValueError`（ブックは変わらない）。Excel が開いていれば `BookLocked`（ブックは変わらない）。
    """
    p = Path(path)
    if not cells:
        return WriteResult(0, [])
    cellmap: dict[tuple[int, int], _Val] = {}
    for ref, v in cells.items():
        cellmap[_parse_ref(ref)] = _normalize(v, formulas, numbers)
    wrote_formulas = sorted(((r, c) for (r, c), (k, _v) in cellmap.items() if k == "f"))
    formula_list = [f"{_col_name(c)}{r}" for r, c in wrote_formulas]
    if formula_list:
        log.info("式で書く: %d セル（計算済みの値は Excel が開くまで無い）%s", len(formula_list), p.name)
    if is_locked(p):
        raise BookLocked(f"{p.name} は Excel などが開いている")

    fd, tmp_name = tempfile.mkstemp(prefix=p.stem + ".", suffix=".tmp", dir=str(p.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(p) as zi:
            part, sheet_id = _find_sheet(zi, sheet)
            new_xml, formula_refs = _patch_sheet(zi.read(part).decode("utf-8"), cellmap)

            names = {i.filename for i in zi.infolist()}
            new_chain: bytes | None = None
            drop_chain = False
            if formula_refs and _CALC_CHAIN in names:
                text, removed, kept = _patch_calc_chain(
                    zi.read(_CALC_CHAIN).decode("utf-8"), sheet_id, {r.upper() for r in formula_refs})
                if removed:
                    log.info("calcChain から %d 項目を消した（数式のセルを文字で上書き・シート %s）", removed, sheet)
                    if kept == 0:
                        drop_chain = True
                        log.warning("calcChain が空になったので部品ごと外した（%s）", p.name)
                    else:
                        new_chain = text.encode("utf-8")

            with zipfile.ZipFile(tmp, "w") as zo:
                for info in zi.infolist():
                    name = info.filename
                    if drop_chain and name == _CALC_CHAIN:
                        continue
                    data = zi.read(name)
                    if name == part:
                        data = new_xml.encode("utf-8")
                    elif name == _CALC_CHAIN and new_chain is not None:
                        data = new_chain
                    elif drop_chain and name in (_WORKBOOK_RELS, _CONTENT_TYPES):
                        data = _drop_calc_chain_refs(name, data)
                    if formula_list and name == _WORKBOOK:
                        data = _set_full_calc_on_load(data)
                    ni = zipfile.ZipInfo(name, info.date_time)
                    ni.compress_type = info.compress_type
                    ni.external_attr = info.external_attr
                    ni.create_system = info.create_system
                    ni.flag_bits = info.flag_bits & 0x800
                    zo.writestr(ni, data)
        try:
            shutil.copymode(p, tmp)
        except OSError:
            pass
        try:
            os.replace(tmp, p)
        except PermissionError as e:
            raise BookLocked(f"{p.name} を置き換えられない（Excel などが開いている）") from e
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                log.warning("一時ファイルを消せなかった: %s", tmp)
    return WriteResult(len(cellmap), formula_list)
