"""集計と照合の部品: ピボット相当・VLOOKUP 相当・件数だけの集計。

純粋な関数だけ。ブック・SDK・盤に触れない。結果は**新しい表**で、元の表（既存のシートの構造）は変えない
（呼び手が新しいシート／新しいブックへ出す）。

表の形は 2 つを受ける（返りは「入力と同じ形」）:
  - `xlsx_read.Table`（dataclass）
  - `table_ops` の辞書 ``{"sheet", "header_row", "columns": [{"letter","header"}], "rows": [{"r","c":{letter: 値}}]}``

列の指定 `col` は見出しの文字。見出しに無ければ列の文字（A・B…）として引く。見つからなければ ValueError（日本語の理由）。
縮退（数値でないセルを飛ばした・キーが重なっていた）は logging の WARNING に残す。
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

log = logging.getLogger(__name__)

__all__ = ["pivot", "lookup_join", "group_summary", "FNS", "FILTER_OPS"]

FNS = ("count", "sum", "avg", "min", "max", "distinct")
FILTER_OPS = ("equals", "ne", "contains", "startswith", "nonempty", "empty", "gt", "ge", "lt", "le")
_FN_LABEL = {"count": "件数", "sum": "合計", "avg": "平均", "min": "最小", "max": "最大", "distinct": "種類数"}
EMPTY_KEY = "(空)"
_LETTER = re.compile(r"^[A-Za-z]{1,3}$")


# ---------------------------------------------------------------- 表の形の吸収


def _letter(n: int) -> str:
    s = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def _text(v: Any) -> str:
    return "" if v is None else str(v)


def _is_dict(t: Any) -> bool:
    return isinstance(t, dict)


def _grid(t: Any) -> tuple[list[str], list[list[str]], list[int]]:
    """（見出しの並び, 各行の値の並び, 各行の Excel 行番号）。"""
    if _is_dict(t):
        cols = t.get("columns") or []
        letters = [c["letter"] for c in cols]
        heads = [_text(c.get("header")) for c in cols]
        rows = [[_text((r.get("c") or {}).get(x)) for x in letters] for r in t.get("rows") or []]
        nums = [int(r.get("r", i + 2)) for i, r in enumerate(t.get("rows") or [])]
        return heads, rows, nums
    letters = [c.letter for c in t.columns]
    heads = [_text(c.header) for c in t.columns]
    rows = [[_text(r.values.get(x)) for x in letters] for r in t.rows]
    return heads, rows, [int(r.r) for r in t.rows]


def _letters_of(t: Any) -> list[str]:
    if _is_dict(t):
        return [c["letter"] for c in t.get("columns") or []]
    return [c.letter for c in t.columns]


def _build(like: Any, sheet: str, heads: list[str], rows: list[list[str]]) -> Any:
    """新しい表（見出しは 1 行目・行は 2 行目から）。`like` と同じ形で返す。"""
    letters = [_letter(i + 1) for i in range(len(heads))]
    if _is_dict(like):
        return {
            "sheet": sheet,
            "header_row": 1,
            "columns": [{"letter": L, "header": h} for L, h in zip(letters, heads)],
            "rows": [{"r": i + 2, "c": {L: v for L, v in zip(letters, row) if v != ""}} for i, row in enumerate(rows)],
        }
    from .xlsx_read import Column, Row, Table  # 辞書の形だけで使う呼び手に openpyxl を要求しない

    return Table(
        sheet=sheet,
        header_row=1,
        columns=[Column(letter=L, index=i + 1, header=h, hidden=False) for i, (L, h) in enumerate(zip(letters, heads))],
        rows=[Row(r=i + 2, hidden=False, values={L: v for L, v in zip(letters, row) if v != ""}) for i, row in enumerate(rows)],
    )


def _resolve(t: Any, heads: list[str], col: str) -> int:
    """見出し→列の文字の順で列の位置を引く。"""
    c = _text(col).strip()
    if c in heads:
        return heads.index(c)
    if _LETTER.match(c):
        letters = _letters_of(t)
        if c.upper() in letters:
            return letters.index(c.upper())
    raise ValueError(f"列「{col}」が表にありません（見出し: {', '.join(h for h in heads if h) or '（なし）'}）")


# ---------------------------------------------------------------- 値の扱い

_NUM_JUNK = re.compile(r"[,\s¥￥$円]")


def _to_num(s: str) -> float | None:
    """表記ゆれ（全角・カンマ・円記号）を均して数にする。数でなければ None。空は None。"""
    x = unicodedata.normalize("NFKC", s)
    x = _NUM_JUNK.sub("", x)
    if x == "":
        return None
    if x.startswith("(") and x.endswith(")"):
        x = "-" + x[1:-1]
    try:
        v = float(x)
    except ValueError:
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def _fmt(v: float) -> str:
    if v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    return format(v, ".12g")


def _sort_key(s: str):
    n = _to_num(s)
    if n is not None and s.strip() != "":
        return (0, n, "")
    if s == EMPTY_KEY:
        return (2, 0.0, "")
    return (1, 0.0, s)


def _test(op: str, cell: str, value: Any) -> bool:
    if op == "nonempty":
        return cell.strip() != ""
    if op == "empty":
        return cell.strip() == ""
    v = _text(value)
    if op == "equals":
        return cell.strip() == v.strip()
    if op == "ne":
        return cell.strip() != v.strip()
    if op == "contains":
        return v in cell
    if op == "startswith":
        return cell.startswith(v)
    if op in ("gt", "ge", "lt", "le"):
        a, b = _to_num(cell), _to_num(v)
        if a is None or b is None:
            return False
        return {"gt": a > b, "ge": a >= b, "lt": a < b, "le": a <= b}[op]
    raise ValueError(f"絞り込みの op「{op}」は使えません（{' / '.join(FILTER_OPS)}）")


def _apply_filters(t: Any, heads: list[str], rows: list[list[str]], filters: list[dict] | None) -> list[list[str]]:
    for f in filters or []:
        op = f.get("op")
        if op not in FILTER_OPS:
            raise ValueError(f"絞り込みの op「{op}」は使えません（{' / '.join(FILTER_OPS)}）")
        i = _resolve(t, heads, f.get("col", ""))
        rows = [r for r in rows if _test(op, r[i], f.get("value"))]
    return rows


# ---------------------------------------------------------------- 集計の 1 セル


class _Spec:
    def __init__(self, fn: str, idx: int | None, label: str, name: str):
        self.fn, self.idx, self.label, self.name = fn, idx, label, name


def _compute(spec: _Spec, recs: list[list[str]], non_numeric: str, skipped: list[int]) -> str:
    fn, i = spec.fn, spec.idx
    if fn == "count":
        if i is None:
            return str(len(recs))
        return str(sum(1 for r in recs if r[i].strip() != ""))
    cells = [r[i] for r in recs]
    if fn == "distinct":
        return str(len({c.strip() for c in cells if c.strip() != ""}))
    nums: list[float] = []
    for c in cells:
        if c.strip() == "":
            continue
        n = _to_num(c)
        if n is None:
            if non_numeric == "error":
                raise ValueError(f"数でないセル「{c}」があり、{_FN_LABEL[fn]}できません（列「{spec.label}」）")
            skipped[0] += 1
            if non_numeric == "zero":
                nums.append(0.0)
            continue
        nums.append(n)
    if not nums:
        return "0" if fn == "sum" else ""
    if fn == "sum":
        return _fmt(sum(nums))
    if fn == "avg":
        return _fmt(sum(nums) / len(nums))
    if fn == "min":
        return _fmt(min(nums))
    return _fmt(max(nums))


# ---------------------------------------------------------------- ピボット


def pivot(
    table: Any,
    rows: list[str],
    cols: list[str] | None = None,
    values: list[dict] | None = None,
    filters: list[dict] | None = None,
    *,
    row_totals: bool = False,
    col_totals: bool = False,
    non_numeric: str = "skip",
    sort: bool = True,
    sheet: str = "集計",
    max_cols: int = 200,
) -> Any:
    """行×列で集計した新しい表を返す。

    values: ``[{"col": 見出し, "fn": count|sum|avg|min|max|distinct, "name": 任意の見出し}]``。
    `count` は col 省略で行数、col 付きで「空でないセルの数」。省略時は行数の「件数」1 つ。
    filters: ``[{"col", "op", "value"}]``（op は FILTER_OPS。gt/ge/lt/le は数で比べる）。
    row_totals: 列の方向の合計（各行の右端に「合計」列）。col_totals: 行の方向の合計（最下行に「合計」行）。
      合計は部分の合計を足すのでなく、該当する行全部を集め直す（平均・種類数も正しい）。
    non_numeric: 数でないセルの扱い。skip＝飛ばす（WARNING に件数）／zero＝0 として数える／error＝ValueError。
    """
    rows, cols = list(rows or []), list(cols or [])
    values = list(values or [{"fn": "count"}])
    if non_numeric not in ("skip", "zero", "error"):
        raise ValueError(f"non_numeric は skip|zero|error（「{non_numeric}」は使えません）")
    heads, grid, _ = _grid(table)
    ridx = [_resolve(table, heads, c) for c in rows]
    cidx = [_resolve(table, heads, c) for c in cols]
    specs: list[_Spec] = []
    for v in values:
        fn = v.get("fn")
        if fn not in FNS:
            raise ValueError(f"集計の fn「{fn}」は使えません（{' / '.join(FNS)}）")
        colname = v.get("col")
        if colname in (None, ""):
            if fn != "count":
                raise ValueError(f"{_FN_LABEL[fn]}には col（集計する列）が要ります")
            specs.append(_Spec(fn, None, "", v.get("name") or _FN_LABEL[fn]))
        else:
            idx = _resolve(table, heads, colname)
            src = heads[idx] or str(colname)
            specs.append(_Spec(fn, idx, src, v.get("name") or f"{_FN_LABEL[fn]}({src})"))
    grid = _apply_filters(table, heads, grid, filters)

    def key(r: list[str], idxs: list[int]) -> tuple[str, ...]:
        return tuple((r[i].strip() or EMPTY_KEY) for i in idxs)

    rkeys: dict[tuple, None] = {}
    ckeys: dict[tuple, None] = {}
    cell: dict[tuple, list[list[str]]] = {}
    for r in grid:
        rk, ck = key(r, ridx), key(r, cidx)
        rkeys.setdefault(rk, None)
        ckeys.setdefault(ck, None)
        cell.setdefault((rk, ck), []).append(r)
    rk_list, ck_list = list(rkeys), list(ckeys)
    if not cidx:
        ck_list = [()]  # 列に並べる軸が無くても、値の列は出す（行が 0 件でも見出しは出る）
    if sort:
        rk_list.sort(key=lambda k: tuple(_sort_key(x) for x in k))
        ck_list.sort(key=lambda k: tuple(_sort_key(x) for x in k))
    if len(ck_list) > max_cols:
        raise ValueError(f"列に並べる値が {len(ck_list)} 種類あり、上限 {max_cols} を超えます（列の指定を見直してください）")

    skipped = [0]

    def _val(spec: _Spec, recs: list[list[str]]) -> str:
        return _compute(spec, recs, non_numeric, skipped)

    multi = len(specs) > 1
    head_out = [heads[i] or _letters_of(table)[i] for i in ridx]
    for ck in ck_list:
        for s in specs:
            if cidx:
                name = " / ".join(ck)
                head_out.append(f"{name} {s.name}" if multi else name)
            else:
                head_out.append(s.name)
    if row_totals and cidx:
        for s in specs:
            head_out.append(f"合計 {s.name}" if multi else "合計")

    def line(rk: tuple, recs_for_row: list[list[str]], by_ck: dict[tuple, list[list[str]]]) -> list[str]:
        out = list(rk)
        for ck in ck_list:
            for s in specs:
                out.append(_val(s, by_ck.get(ck, [])))
        if row_totals and cidx:
            for s in specs:
                out.append(_val(s, recs_for_row))
        return out

    out_rows: list[list[str]] = []
    if not ridx:
        allrecs = [r for r in grid]
        by_ck = {ck: cell.get(((), ck), []) for ck in ck_list}
        out_rows.append(line((), allrecs, by_ck))
    else:
        for rk in rk_list:
            by_ck = {ck: cell.get((rk, ck), []) for ck in ck_list}
            recs = [r for ck in ck_list for r in by_ck[ck]]
            out_rows.append(line(rk, recs, by_ck))
    if col_totals and ridx:
        by_ck = {ck: [r for rk in rk_list for r in cell.get((rk, ck), [])] for ck in ck_list}
        tot = line(("合計",) + ("",) * (len(ridx) - 1), list(grid), by_ck)
        out_rows.append(tot)
    if skipped[0]:
        log.warning("pivot: 数でないセル %d 個を%s", skipped[0], "0 として数えた" if non_numeric == "zero" else "飛ばした")
    return _build(table, sheet, head_out, out_rows)


def group_summary(table: Any, by: list[str], *, sheet: str = "件数") -> Any:
    """`by` の列ごとの件数だけの集計（新しい表。末尾の列が「件数」）。"""
    if not by:
        raise ValueError("集計する列（by）を 1 つ以上指定してください")
    return pivot(table, rows=list(by), values=[{"fn": "count"}], sheet=sheet)


# ---------------------------------------------------------------- 照合


def _norm_key(s: str) -> str:
    """全角半角・大小・空白（全角の空白・途中の空白も）を均す。"""
    x = unicodedata.normalize("NFKC", s)
    x = re.sub(r"\s+", "", x)
    return x.casefold()


def lookup_join(
    left: Any,
    right: Any,
    left_key: str,
    right_key: str,
    take: dict[str, str],
    how: str = "left",
    normalize: bool = True,
    *,
    on_duplicate: str = "first",
    sheet: str | None = None,
) -> tuple[Any, list[int]]:
    """`left` の各行に、`right` の同じキーの行から `take`（右の列→左に足す見出し）を足した新しい表と、
    見つからなかった `left` の行番号（元の表の Excel 行）を返す。

    how: left＝見つからない行も残す（足す列は空）／inner＝見つからない行を落とす。
    normalize: キーの全角半角・大小・空白を均して比べる。偽なら文字そのまま（前後の空白だけ除く）。
    on_duplicate: `right` にキーが重なるとき first＝最初の行（VLOOKUP 相当）／last／error。
    結果の行は 2 行目から振り直す（行番号の対応は戻り値の unmatched が元の表の行を指す）。
    左のキーが空の行は、右の空のキーとは結び付けず「見つからない」に数える。
    """
    if how not in ("left", "inner"):
        raise ValueError(f"how は left|inner（「{how}」は使えません）")
    if on_duplicate not in ("first", "last", "error"):
        raise ValueError(f"on_duplicate は first|last|error（「{on_duplicate}」は使えません）")
    if not take:
        raise ValueError("足す列（take）を 1 つ以上指定してください")
    lh, lg, ln = _grid(left)
    rh, rg, _rn = _grid(right)
    lk = _resolve(left, lh, left_key)
    rk = _resolve(right, rh, right_key)
    tk = [(_resolve(right, rh, src), dst) for src, dst in take.items()]
    new_heads = [dst or rh[i] for i, dst in tk]
    clash = [h for h in new_heads if h in lh]
    if clash or len(set(new_heads)) != len(new_heads):
        raise ValueError(f"足す列の見出し「{(clash or new_heads)[0]}」が左の表の見出しと重なります（take の見出しを変えてください）")

    norm = _norm_key if normalize else (lambda s: s.strip())
    index: dict[str, list[str]] = {}
    dups = 0
    for r in rg:
        k = norm(r[rk])
        if k == "":
            continue
        if k in index:
            dups += 1
            if on_duplicate == "error":
                raise ValueError(f"右の表のキー「{r[rk]}」が重なっています")
            if on_duplicate == "first":
                continue
        index[k] = r
    if dups:
        log.warning("lookup_join: 右の表のキーの重なり %d 件（%s を使った）", dups, "最初の行" if on_duplicate == "first" else "最後の行")

    out: list[list[str]] = []
    unmatched: list[int] = []
    for r, rown in zip(lg, ln):
        k = norm(r[lk])
        hit = index.get(k) if k != "" else None
        if hit is None:
            unmatched.append(rown)
            if how == "inner":
                continue
            out.append(list(r) + [""] * len(tk))
        else:
            out.append(list(r) + [hit[i] for i, _ in tk])
    if unmatched:
        log.warning("lookup_join: 見つからない行 %d 件（%s）", len(unmatched), "落とした" if how == "inner" else "空で残した")
    left_sheet = left.get("sheet") if _is_dict(left) else left.sheet
    return _build(left, sheet or f"{left_sheet}(照合)", list(lh) + new_heads, out), unmatched
