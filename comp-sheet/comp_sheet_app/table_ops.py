"""表の操作の部品（表の操作全部の純粋関数エンジン）。

純粋な関数だけ。ブック・SDK・盤に触れない。専門家（AI）が出した op の並びを表に当て、
書き戻すセルは `cell_writes` で「値の変わったセルだけ」を引く。

表の形::

    {"sheet": str, "header_row": int,
     "columns": [{"letter": "A", "header": "氏名"}, ...],
     "rows": [{"r": 2, "c": {"A": "…"}}, ...],
     "keep_layout": bool}   # 任意。式・書式・結合のある既存のブックなら True（呼び手が付ける）

- `keep_layout` が真の表では、行や列の並びを変える op（sort・delete_rows・move_rows・dedupe・
  move_column・delete_column・途中への add_column／add_rows）を断る（式の参照がずれるため）。
  無い・偽なら自由に並べ替える（comp-sheet が作った新しい表）。
  ⚠ 式の参照の振り直しは、表の値に式の文字（`=…`）が載っているときだけ効く。ブックを読み直すと
  式ではなく控えの値になる（`xlsx_read` は data_only）ので、comp-sheet が作ったブックでも
  式を書いた後の回で並べ替えるなら、呼び手が keep_layout を付ける（付けないと式の行がずれる）。
- 値は文字。行番号は Excel の行（見出しの行の下から）。行や列の並びを変えた後は振り直し、
  表の中の式（`=` で始まる値）の同じシートへの参照も振り直しに合わせて書き換える。
- 失敗した op は飛ばして残りを当てる（op は全部当たるか何も当たらないか）。
"""

from __future__ import annotations

import copy
import functools
import logging
import re
from typing import Any

from . import row_notes
from .row_notes import removed_note  # noqa: F401 — 消えた行の数の言い方（呼び手はここから引く）

log = logging.getLogger(__name__)

__all__ = ["apply", "cell_writes", "describe", "OPS_DOC"]


class OpError(Exception):
    """op を当てられない理由（人に見せる文）。"""


# ---------------------------------------------------------------- 列の文字

class LayoutRefused(OpError):
    """並びを変える op を keep_layout の表に当てた（呼ぶ側は、元を触らず新しいシートに結果を出せる）。"""


_LETTER = re.compile(r"^[A-Za-z]{1,3}$")
_ADDR = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


def _num(letter: str) -> int:
    n = 0
    for ch in letter.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def _letter(n: int) -> str:
    s = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def _s(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return format(v, ".15g")
    return str(v)


# ---------------------------------------------------------------- 表の読み書き


def _norm(table: dict[str, Any] | None) -> dict[str, Any]:
    t = copy.deepcopy(table or {})
    t.setdefault("sheet", "")
    t["header_row"] = int(t.get("header_row") or 1)
    t["columns"] = [{**c, "letter": str(c["letter"]).upper(), "header": _s(c.get("header"))}
                    for c in (t.get("columns") or [])]
    t["columns"].sort(key=lambda c: _num(c["letter"]))
    rows = []
    for row in t.get("rows") or []:
        r = int(row["r"])
        if r <= t["header_row"]:
            continue  # 見出しの行（とその上）は columns が持つ
        rows.append({**row, "r": r, "c": {str(k).upper(): _s(v) for k, v in (row.get("c") or {}).items()}})
    rows.sort(key=lambda x: x["r"])
    t["rows"] = rows
    return t


def _col(t: dict[str, Any], ref: Any) -> dict[str, Any]:
    """列を見出しか文字で引く（見出しの完全一致が先・次に文字・次に「B列」）。"""
    key = _s(ref).strip()
    if not key:
        raise OpError("列の指定が空です")
    for c in t["columns"]:
        if c["header"] == key:
            return c
    cand = key[:-1] if key.endswith("列") else key
    if _LETTER.match(cand):
        for c in t["columns"]:
            if c["letter"] == cand.upper():
                return c
    heads = "・".join(c["header"] or c["letter"] for c in t["columns"]) or "（列なし）"
    raise OpError(f"列「{key}」がありません（ある列: {heads}）")


def _cols(t: dict[str, Any], refs: Any) -> list[dict[str, Any]]:
    if isinstance(refs, (str, int)):
        refs = [refs]
    return [_col(t, x) for x in (refs or [])]


def _next_letter(t: dict[str, Any]) -> str:
    return _letter(max((_num(c["letter"]) for c in t["columns"]), default=0) + 1)


def _guard_layout(t: dict[str, Any], what: str) -> None:
    if t.get("keep_layout"):
        raise LayoutRefused(f"{what}はできません: このブックには式・書式・結合があり、行や列の並びを変えると"
                      "式の参照がずれます。値を書き換える op（set_cells・fill）か、"
                      "aggregate で別のシートに出すならできます")


def _last_r(t: dict[str, Any]) -> int:
    return max((row["r"] for row in t["rows"]), default=t["header_row"])


def _row_values(t: dict[str, Any], vals: Any) -> dict[str, str]:
    """1 行の値（並び or {見出し|文字: 値}）を {文字: 値} にする。"""
    out: dict[str, str] = {}
    if isinstance(vals, dict):
        for k, v in vals.items():
            out[_col(t, k)["letter"]] = _s(v)
    elif isinstance(vals, (list, tuple)):
        if len(vals) > len(t["columns"]):
            raise OpError(f"値が {len(vals)} 個あり、列（{len(t['columns'])} 列）より多いです")
        for c, v in zip(t["columns"], vals):
            out[c["letter"]] = _s(v)
    else:
        raise OpError("行は値の並びか {見出し: 値} で渡してください")
    return {k: v for k, v in out.items() if v != ""}


# ---------------------------------------------------------------- 振り直し（式の参照も）

_REF = re.compile(r"(?<![A-Za-z0-9_.!$])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(!])")


def _rewrite_formula(v: str, col_map: dict[str, str], row_map: dict[int, int]) -> str:
    if not v.startswith("="):
        return v
    parts = re.split(r'("[^"]*")', v)  # 文字列の中は書き換えない

    def sub(m: re.Match[str]) -> str:
        cd, col, rd, row = m.group(1), m.group(2), m.group(3), int(m.group(4))
        col2 = col_map.get(col, col)
        row2 = row_map.get(row, row)
        if col2 is None or row2 is None:
            return "#REF!"
        return f"{cd}{col2}{rd}{row2}"

    return "".join(p if p.startswith('"') else _REF.sub(sub, p) for p in parts)


def _remap(t: dict[str, Any], col_map: dict[str, str | None] | None = None,
           renumber: bool = False, gone_rows: set[int] | None = None) -> None:
    """列の文字を col_map で付け替え、renumber なら行を今の並び順で見出しの下から振り直す。
    表の中の式の参照も合わせて書き換える。col_map の値 None は消えた列。"""
    col_map = dict(col_map or {})
    row_map: dict[int, int | None] = {r: None for r in (gone_rows or set())}
    if renumber:
        for i, row in enumerate(t["rows"]):
            row_map[row["r"]] = t["header_row"] + 1 + i
    if col_map:
        for c in t["columns"]:
            c["letter"] = col_map.get(c["letter"]) or c["letter"]
        t["columns"].sort(key=lambda c: _num(c["letter"]))
    for row in t["rows"]:
        if col_map:
            row["c"] = {(col_map.get(k) or k): v for k, v in row["c"].items()
                        if not (k in col_map and col_map[k] is None)}
        if renumber:
            row["r"] = row_map[row["r"]]
    if col_map or row_map:
        for row in t["rows"]:
            row["c"] = {k: _rewrite_formula(v, col_map, row_map) for k, v in row["c"].items()}


def _shift_cols(t: dict[str, Any], start: int, delta: int) -> dict[str, str | None]:
    """start（番号）以降の列を delta ずらす写像。"""
    m: dict[str, str | None] = {}
    for c in t["columns"]:
        n = _num(c["letter"])
        if n >= start:
            m[c["letter"]] = _letter(n + delta)
    for row in t["rows"]:
        for k in row["c"]:
            n = _num(k)
            if n >= start and k not in m:
                m[k] = _letter(n + delta)
    return m


# ---------------------------------------------------------------- op: 作る


def _op_create_table(t: dict[str, Any], op: dict[str, Any]) -> None:
    if t["columns"] or t["rows"]:
        raise OpError("表がもうあります（create_table は空の表からだけ。列や行を足すなら add_column・add_rows）")
    heads = [_s(h).strip() for h in (op.get("columns") or [])]
    if not heads or any(not h for h in heads):
        raise OpError("columns に見出しを 1 つ以上（空でなく）渡してください")
    if len(set(heads)) != len(heads):
        raise OpError("見出しが重なっています: " + "・".join(sorted({h for h in heads if heads.count(h) > 1})))
    if op.get("sheet"):
        t["sheet"] = _s(op["sheet"])
    t["columns"] = [{"letter": _letter(i + 1), "header": h} for i, h in enumerate(heads)]
    rows = []
    for i, vals in enumerate(op.get("rows") or []):
        rows.append({"r": t["header_row"] + 1 + i, "c": _row_values(t, vals)})
    t["rows"] = rows


# ---------------------------------------------------------------- op: 列


def _op_add_column(t: dict[str, Any], op: dict[str, Any]) -> None:
    header = _s(op.get("header")).strip()
    if not header:
        raise OpError("header（見出し）を渡してください")
    if any(c["header"] == header for c in t["columns"]):
        raise OpError(f"列「{header}」はもうあります")
    if op.get("after"):
        n = _num(_col(t, op["after"])["letter"]) + 1
        if n <= max((_num(c["letter"]) for c in t["columns"]), default=0):
            _guard_layout(t, "途中への列の追加")
            _remap(t, _shift_cols(t, n, 1))
        letter = _letter(n)
    else:
        letter = _next_letter(t)
    t["columns"].append({"letter": letter, "header": header})
    t["columns"].sort(key=lambda c: _num(c["letter"]))
    vals = op.get("values") or {}
    if not isinstance(vals, dict):
        raise OpError("values は {行番号: 値} か {\"*\": 値} で渡してください")
    if "*" in vals:
        for row in t["rows"]:
            _put(row, letter, vals["*"])
    by_r = {row["r"]: row for row in t["rows"]}
    for k, v in vals.items():
        if k == "*":
            continue
        try:
            r = int(k)
        except (TypeError, ValueError):
            raise OpError(f"values の行番号「{k}」が数ではありません") from None
        if r not in by_r:
            raise OpError(f"{r} 行目はありません")
        _put(by_r[r], letter, v)


def _put(row: dict[str, Any], letter: str, v: Any) -> None:
    v = _s(v)
    if v == "":
        row["c"].pop(letter, None)
    else:
        row["c"][letter] = v


def _op_delete_column(t: dict[str, Any], op: dict[str, Any]) -> None:
    c = _col(t, op.get("col"))
    _guard_layout(t, "列の削除")
    n = _num(c["letter"])
    t["columns"] = [x for x in t["columns"] if x is not c]
    for row in t["rows"]:
        row["c"].pop(c["letter"], None)
    m: dict[str, str | None] = {c["letter"]: None}
    m.update(_shift_cols(t, n + 1, -1))
    _remap(t, m)


def _op_rename_column(t: dict[str, Any], op: dict[str, Any]) -> None:
    c = _col(t, op.get("col"))
    header = _s(op.get("header")).strip()
    if not header:
        raise OpError("header（新しい見出し）を渡してください")
    if any(x["header"] == header and x is not c for x in t["columns"]):
        raise OpError(f"列「{header}」はもうあります")
    c["header"] = header


def _op_move_column(t: dict[str, Any], op: dict[str, Any]) -> None:
    """col を to の位置へ（Excel の「切り取って挿入」）。to は文字か見出し（その列のいた位置）。"""
    c = _col(t, op.get("col"))
    to_ref = _s(op.get("to")).strip()
    if not to_ref:
        raise OpError("to（移す先の列の文字か見出し）を渡してください")
    try:
        dst = _num(_col(t, to_ref)["letter"])
    except OpError:
        cand = to_ref[:-1] if to_ref.endswith("列") else to_ref
        if not _LETTER.match(cand):
            raise
        dst = _num(cand.upper())
    src = _num(c["letter"])
    if dst == src:
        return
    _guard_layout(t, "列の移動")
    m: dict[str, str | None] = {}
    letters = {x["letter"] for x in t["columns"]} | {k for row in t["rows"] for k in row["c"]}
    for k in letters:
        n = _num(k)
        if n == src:
            m[k] = _letter(dst)
        elif src < n <= dst:
            m[k] = _letter(n - 1)
        elif dst <= n < src:
            m[k] = _letter(n + 1)
    _remap(t, m)


# ---------------------------------------------------------------- op: 行


def _op_add_rows(t: dict[str, Any], op: dict[str, Any]) -> None:
    rows = op.get("rows")
    if not isinstance(rows, list) or not rows:
        raise OpError("rows に 1 行以上を渡してください")
    if not t["columns"]:
        raise OpError("列がありません（先に create_table か add_column）")
    new = [{"r": 0, "c": _row_values(t, vals)} for vals in rows]
    at = op.get("at")
    if at in (None, ""):
        base = _last_r(t)
        for i, row in enumerate(new):
            row["r"] = base + 1 + i
        t["rows"].extend(new)
        return
    try:
        at = int(at)
    except (TypeError, ValueError):
        raise OpError(f"at「{at}」が行番号ではありません") from None
    if at <= t["header_row"]:
        raise OpError(f"at は見出しの行（{t['header_row']} 行目）より下の行番号にしてください")
    if at > _last_r(t):
        base = _last_r(t)
        for i, row in enumerate(new):
            row["r"] = base + 1 + i
        t["rows"].extend(new)
        return
    _guard_layout(t, "途中への行の追加")
    k = len(new)
    row_map = {}
    for row in t["rows"]:
        if row["r"] >= at:
            row_map[row["r"]] = row["r"] + k
    for row in t["rows"]:
        if row["r"] in row_map:
            row["r"] = row_map[row["r"]]
    for i, row in enumerate(new):
        row["r"] = at + i
    t["rows"].extend(new)
    t["rows"].sort(key=lambda x: x["r"])
    for row in t["rows"]:
        row["c"] = {kk: _rewrite_formula(v, {}, row_map) for kk, v in row["c"].items()}


_NUM = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def _to_num(v: str) -> float | None:
    s = v.strip().replace(",", "")
    if s.endswith("%"):
        s = s[:-1]
    return float(s) if s and _NUM.match(s) else None


def _match(v: str, cmp: str, want: Any) -> bool:
    w = _s(want)
    cmp = (cmp or "=").strip()
    if cmp in ("=", "==", "eq"):
        return v == w
    if cmp in ("!=", "<>", "ne"):
        return v != w
    if cmp == "contains":
        return w in v
    if cmp == "not_contains":
        return w not in v
    if cmp == "empty":
        return v.strip() == ""
    if cmp == "not_empty":
        return v.strip() != ""
    if cmp in ("<", "<=", ">", ">="):
        a, b = _to_num(v), _to_num(w)
        if a is None or b is None:
            return False
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[cmp]
    raise OpError(f"比べ方「{cmp}」は知りません（=・!=・contains・not_contains・empty・not_empty・<・<=・>・>=）")


def _pick_rows(t: dict[str, Any], op: dict[str, Any]) -> list[dict[str, Any]]:
    if op.get("where"):
        w = op["where"]
        if not isinstance(w, dict):
            raise OpError("where は {col, op, value} で渡してください")
        unknown = sorted(set(map(str, w)) - {"col", "op", "value"})
        if unknown:  # 黙って捨てると比べ方が「=」になり、違う行を消す
            raise OpError(f"where の {'・'.join(unknown)} は知りません。{{col, op, value}} で渡してください（比べ方は op）")
        c = _col(t, w.get("col"))
        return [row for row in t["rows"] if _match(row["c"].get(c["letter"], ""), w.get("op", "="), w.get("value"))]
    nums = op.get("rows")
    if not isinstance(nums, list) or not nums:
        raise OpError("rows（行番号の並び）か where を渡してください")
    by_r = {row["r"]: row for row in t["rows"]}
    out = []
    for x in nums:
        try:
            r = int(x)
        except (TypeError, ValueError):
            raise OpError(f"行番号「{x}」が数ではありません") from None
        if r not in by_r:
            raise OpError(f"{r} 行目はありません")
        if by_r[r] not in out:
            out.append(by_r[r])
    return out


def _op_delete_rows(t: dict[str, Any], op: dict[str, Any]) -> None:
    gone = _pick_rows(t, op)
    if not gone:
        return
    _guard_layout(t, "行の削除")
    ids = {id(x) for x in gone}
    t["rows"] = [row for row in t["rows"] if id(row) not in ids]
    _remap(t, renumber=True, gone_rows={x["r"] for x in gone})


def _op_move_rows(t: dict[str, Any], op: dict[str, Any]) -> None:
    """rows（行番号）を to の行の前へ（to は今の行番号・"top"・"bottom"）。"""
    moving = _pick_rows(t, op)
    to = op.get("to")
    if to in (None, ""):
        raise OpError("to（移す先の行番号か top／bottom）を渡してください")
    _guard_layout(t, "行の移動")
    ids = {id(x) for x in moving}
    rest = [row for row in t["rows"] if id(row) not in ids]
    if to == "top":
        i = 0
    elif to == "bottom":
        i = len(rest)
    else:
        try:
            to_r = int(to)
        except (TypeError, ValueError):
            raise OpError(f"to「{to}」が行番号でも top／bottom でもありません") from None
        i = next((k for k, row in enumerate(rest) if row["r"] >= to_r), len(rest))
    t["rows"] = rest[:i] + moving + rest[i:]
    _remap(t, renumber=True)


# ---------------------------------------------------------------- op: 並べ替え


def _order_rank(order: list[str], v: str) -> int | None:
    if v in order:
        return order.index(v)
    for i, o in enumerate(order):  # 「企画」で「企画課」も拾う
        if o and o in v:
            return i
    return None


def _cmp_vals(a: str, b: str) -> int:
    ea, eb = a.strip() == "", b.strip() == ""
    if ea or eb:
        return 0 if ea and eb else (1 if ea else -1)
    na, nb = _to_num(a), _to_num(b)
    if na is not None and nb is not None:
        return (na > nb) - (na < nb)
    if (na is None) != (nb is None):
        return -1 if na is not None else 1  # 数が先
    return (a > b) - (a < b)


def _op_sort(t: dict[str, Any], op: dict[str, Any]) -> None:
    keys = list(op.get("keys") or [])
    order = op.get("order") or {}
    if not isinstance(order, dict):
        raise OpError("order は {列: [値の並び]} で渡してください")
    for k in order:  # keys に無い order の列は後ろのキーに足す
        if not any(_s(x.get("col") if isinstance(x, dict) else x) == _s(k) for x in keys):
            keys.append({"col": k})
    if not keys:
        raise OpError("keys（並べる列）を 1 つ以上渡してください")
    spec = []
    for k in keys:
        if not isinstance(k, dict):
            k = {"col": k}
        c = _col(t, k.get("col"))
        ordl = None
        for ok, ov in order.items():
            if _col(t, ok) is c:
                if not isinstance(ov, list):
                    raise OpError("order の値は値の並び（リスト）で渡してください")
                ordl = [_s(x) for x in ov]
        spec.append((c["letter"], bool(k.get("desc")), ordl))
    _guard_layout(t, "並べ替え")

    def cmp(x: dict[str, Any], y: dict[str, Any]) -> int:
        for letter, desc, ordl in spec:
            a, b = x["c"].get(letter, ""), y["c"].get(letter, "")
            if ordl is not None:
                ra, rb = _order_rank(ordl, a), _order_rank(ordl, b)
                if ra is not None or rb is not None:
                    if ra is None or rb is None:
                        d = -1 if rb is None else 1  # 並びにある値が先
                        if d:
                            return d
                    else:
                        d = (ra > rb) - (ra < rb)
                        if d:
                            return -d if desc else d
                    continue
            d = _cmp_vals(a, b)
            if d:
                empty = a.strip() == "" or b.strip() == ""
                return d if (empty or not desc) else -d  # 空は降順でも最後
        return 0

    # 区切り・小計・注記の行は元の位置のまま、その間の行どうしを並べる
    t["rows"], kept = row_notes.sort_between(t["rows"], len(t["columns"]), functools.cmp_to_key(cmp))
    if kept:
        t["kept_in_place"] = list(t.get("kept_in_place") or []) + kept
    _remap(t, renumber=True)


# ---------------------------------------------------------------- op: セル・式


def _op_set_cells(t: dict[str, Any], op: dict[str, Any]) -> None:
    cells = op.get("cells")
    if not isinstance(cells, dict) or not cells:
        raise OpError("cells に {\"B3\": 値} を 1 つ以上渡してください")
    hr = t["header_row"]
    by_r = {row["r"]: row for row in t["rows"]}
    for addr, v in cells.items():
        m = _ADDR.match(_s(addr).strip())
        if not m:
            raise OpError(f"セル「{addr}」が番地（B3 の形）ではありません")
        letter, r = m.group(1).upper(), int(m.group(2))
        if r < hr:
            raise OpError(f"{addr} は見出しの行（{hr} 行目）より上で、表の外です")
        col = next((c for c in t["columns"] if c["letter"] == letter), None)
        if r == hr:
            if col is None:
                t["columns"].append({"letter": letter, "header": _s(v)})
                t["columns"].sort(key=lambda c: _num(c["letter"]))
            else:
                col["header"] = _s(v)
            continue
        if col is None:  # 見出しの無い列へ書く（見出しは空のまま）
            t["columns"].append({"letter": letter, "header": ""})
            t["columns"].sort(key=lambda c: _num(c["letter"]))
        if r not in by_r:
            by_r[r] = {"r": r, "c": {}}
            t["rows"].append(by_r[r])
            t["rows"].sort(key=lambda x: x["r"])
        _put(by_r[r], letter, v)


def _op_fill(t: dict[str, Any], op: dict[str, Any]) -> None:
    c = _col(t, op.get("col"))
    has_v, has_f = "value" in op, bool(op.get("formula"))
    if has_v == has_f:
        raise OpError("value か formula のどちらか一方を渡してください")
    rows = _pick_rows(t, op) if op.get("where") or op.get("rows") else t["rows"]
    if has_f:
        f = _s(op["formula"]).strip()
        if not f.startswith("="):
            f = "=" + f
        if "{r}" not in f:
            raise OpError("formula には行番号の場所を {r} で書いてください（例 =LEN(B{r})）")
        for row in rows:
            _put(row, c["letter"], f.replace("{r}", str(row["r"])))
    else:
        for row in rows:
            _put(row, c["letter"], op["value"])


# ---------------------------------------------------------------- op: 重複をまとめる


_PH = re.compile(r"\{([^{}]+)\}")


def _uniq(vals: list[str]) -> list[str]:
    out: list[str] = []
    for v in vals:
        if v.strip() and v not in out:
            out.append(v)
    return out


def _op_dedupe(t: dict[str, Any], op: dict[str, Any]) -> None:
    keys = _cols(t, op.get("key_cols"))
    if not keys:
        raise OpError("key_cols（同じ人・同じ物とみなす列）を 1 つ以上渡してください")
    merge = op.get("merge") or {}
    if not isinstance(merge, dict):
        raise OpError("merge は {列: \"join\" | \"first\"} で渡してください")
    how: dict[str, str] = {}
    for k, v in merge.items():
        if v not in ("join", "first"):
            raise OpError(f"merge の「{k}」は join か first にしてください（{v}）")
        how[_col(t, k)["letter"]] = v
    sep = _s(op.get("sep") or "／")
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in t["rows"]:
        kv = tuple(row["c"].get(c["letter"], "").strip() for c in keys)
        if all(x == "" for x in kv):
            continue  # キーが空の行はまとめない
        groups.setdefault(kv, []).append(row)
    dups = [g for g in groups.values() if len(g) > 1]
    if not dups:
        return
    _guard_layout(t, "重複のまとめ")
    note_letter = None
    if op.get("note_col"):
        try:
            note_letter = _col(t, op["note_col"])["letter"]
        except OpError:
            note_letter = _next_letter(t)
            t["columns"].append({"letter": note_letter, "header": _s(op["note_col"]).strip()})
    template = _s(op.get("note") or "{n} 行をまとめた（元の {rows} 行目）")
    letters = [c["letter"] for c in t["columns"]]
    gone: set[int] = set()
    for g in dups:
        keep, others = g[0], g[1:]
        merged = {}
        for letter in letters:
            vals = [row["c"].get(letter, "") for row in g]
            if how.get(letter) == "join":
                merged[letter] = sep.join(_uniq(vals))
            else:  # first（既定）: 最初の空でない値
                merged[letter] = next((v for v in vals if v.strip()), "")
        if note_letter:
            def ph(m: re.Match[str], g: list[dict[str, Any]] = g, keep: dict[str, Any] = keep,
                   others: list[dict[str, Any]] = others) -> str:
                name = m.group(1)
                if name == "n":
                    return str(len(g))
                if name == "rows":
                    return "・".join(str(row["r"]) for row in g)
                c = _col(t, name)
                kv = keep["c"].get(c["letter"], "")
                return sep.join(v for v in _uniq([row["c"].get(c["letter"], "") for row in others]) if v != kv)

            text = _PH.sub(ph, template)
            old = keep["c"].get(note_letter, "")
            merged[note_letter] = f"{old}；{text}" if old.strip() else text
        keep["c"] = {k: v for k, v in merged.items() if v != ""}
        gone.update(row["r"] for row in others)
    t["rows"] = [row for row in t["rows"] if row["r"] not in gone]
    _remap(t, renumber=True, gone_rows=gone)


# ---------------------------------------------------------------- op: 集計（別のシートへ）

_FN_NAME = {"count": "件数", "sum": "合計", "avg": "平均", "min": "最小", "max": "最大"}
_AGG_KEYS = {"op", "group_by", "metrics", "to_sheet", "sort_by", "desc", "total", "pivot", "pivot_order"}
_METRIC_KEYS = {"col", "product", "fn", "as"}
_PIVOT_MAX = 100
_TOTAL = "合計"
_BLANK = "（空）"


def _head(c: dict[str, Any]) -> str:
    return c["header"] or c["letter"]


def _factor(v: str) -> float | None:
    """掛ける値。% の付いた文字は百分の一にする。"""
    n = _to_num(v)
    return n / 100 if n is not None and v.strip().endswith("%") else n


def _products(t: dict[str, Any], cols: list[dict[str, Any]]) -> dict[int, float | None]:
    """行ごとの掛け算（全部空の行は None）。一部が数でない行があれば断る（黙って抜くと合計が小さくなる）。"""
    out: dict[int, float | None] = {}
    for row in t["rows"]:
        vals = [row["c"].get(c["letter"], "") for c in cols]
        if not any(v.strip() for v in vals):
            out[row["r"]] = None
            continue
        x = 1.0
        for c, v in zip(cols, vals):
            n = _factor(v)
            if n is None:
                shown = f"値「{v}」" if v.strip() else "空"
                raise OpError(f"{row['r']} 行目の「{_head(c)}」が数ではありません（{shown}）。掛ける列が全部数の行だけ"
                              "計算できます。その値を直すか、行を除いた表で集計してください")
            x *= n
        out[row["r"]] = x
    return out


def _metric(t: dict[str, Any], m: Any) -> dict[str, Any]:
    m = m if isinstance(m, dict) else {}
    fn = _s(m.get("fn")).strip()
    if fn not in _FN_NAME:
        raise OpError(f"fn「{fn}」は知りません（count・sum・avg・min・max）")
    extra = sorted(set(m) - _METRIC_KEYS)
    if extra:
        raise OpError(f"metrics の {'・'.join(extra)} は知りません（col・product・fn・as）")
    out: dict[str, Any] = {"fn": fn, "letter": None, "col": "", "src": None, "products": None}
    if m.get("product"):
        if fn == "count":
            raise OpError("count は product に使えません（sum・avg・min・max）")
        if m.get("col"):
            raise OpError("metrics の col と product はどちらか一方にしてください")
        cols = _cols(t, m["product"])
        if len(cols) < 2:
            raise OpError("product は掛ける列を 2 つ以上渡してください（1 列なら col）")
        out["products"] = _products(t, cols)
        head = f"{'×'.join(map(_head, cols))}の{_FN_NAME[fn]}"
    elif m.get("col"):
        c = _col(t, m["col"])
        out.update(letter=c["letter"], col=_head(c), src=c.get("src") if fn in ("min", "max") else None)
        head = f"{_head(c)}の{_FN_NAME[fn]}"
    elif fn != "count":
        raise OpError(f"{fn} には col が要ります")
    else:
        head = _FN_NAME[fn]
    out["head"] = _s(m.get("as")).strip() or head
    return out


def _calc(m: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    """1 つの組の値。count・sum は対象が無ければ 0、avg・min・max は空。"""
    fn, letter = m["fn"], m["letter"]
    cells = [row["c"].get(letter, "") for row in rows] if letter else []
    if fn == "count":
        return str(len(rows) if letter is None else sum(1 for v in cells if v.strip()))
    if m["products"] is not None:
        nums = [x for x in (m["products"][row["r"]] for row in rows) if x is not None]
    else:
        nums = [n for n in (_to_num(v) for v in cells) if n is not None]
    if fn == "sum":
        return _s(round(float(sum(nums)), 10))
    if fn == "avg":
        return _s(round(sum(nums) / len(nums), 10)) if nums else ""
    if nums:
        return _s(min(nums) if fn == "min" else max(nums))
    ss = [v for v in cells if v.strip()]  # 数の無い列（日付の文字など）は文字として比べる
    return (min(ss) if fn == "min" else max(ss)) if ss else ""


def _left_out(t: dict[str, Any], spec: list[dict[str, Any]]) -> dict[str, int]:
    """計算に入らなかった「数でない値」の数（見出しごと）。sum・avg で数が 1 つも無い列は断る。"""
    out: dict[str, int] = {}
    for m in spec:
        if m["letter"] is None or m["fn"] == "count":
            continue
        filled = [v for v in (row["c"].get(m["letter"], "") for row in t["rows"]) if v.strip()]
        texts = sum(1 for v in filled if _to_num(v) is None)
        if not texts:
            continue
        if texts == len(filled):
            if m["fn"] in ("sum", "avg"):
                raise OpError(f"列「{m['col']}」に数がないので{_FN_NAME[m['fn']]}は出せません")
            continue
        out[m["head"]] = texts
        log.warning("table_ops: aggregate %r left out %d non-numeric cell(s)", m["head"], texts)
    return out


def _op_aggregate(t: dict[str, Any], op: dict[str, Any]) -> None:
    unknown = sorted(set(op) - _AGG_KEYS)
    if unknown:  # 黙って捨てると「並べた」「合計行を付けた」と嘘になる
        raise OpError(f"aggregate の {'・'.join(unknown)} は知りません（group_by・metrics・to_sheet・sort_by・desc・"
                      "total・pivot・pivot_order）")
    to_sheet = _s(op.get("to_sheet")).strip()
    if not to_sheet:
        raise OpError("to_sheet（結果を出す新しいシートの名前）を渡してください")
    if to_sheet.casefold() == str(t.get("sheet") or "").casefold():
        raise OpError(f"to_sheet「{to_sheet}」は今の表のシートです（別のシートの名前にしてください）")
    if any(str(x.get("sheet") or "").casefold() == to_sheet.casefold() for x in t.get("extra_sheets") or []):
        raise OpError(f"to_sheet「{to_sheet}」はこの回の別の集計と同じ名前です（別の名前にしてください）")
    gb = _cols(t, op.get("group_by"))
    metrics = op.get("metrics") or []
    if not isinstance(metrics, list) or not metrics:
        raise OpError("metrics に [{col, fn}] を 1 つ以上渡してください（fn は count・sum・avg・min・max）")
    data, skipped = row_notes.data_rows(t)  # 区切り・小計・注記の行は数えない
    if skipped and not data:
        raise OpError(f"集計に数える行がありません（{len(skipped)} 行の全部が区切り・小計・注記の行に見えます）")
    view = dict(t, rows=data)
    spec = [_metric(view, m) for m in metrics]
    left = _left_out(view, spec)
    row_notes.note_duplicates_counted(t)
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in data:
        groups.setdefault(tuple(row["c"].get(c["letter"], "") for c in gb), []).append(row)
    heads = [_head(c) for c in gb]
    srcs = [c.get("src") for c in gb]  # 値の型を写す元の列（無ければ None）
    # 結果の値の列は (指標, その列に入る行を選ぶ関数)
    value_cols: list[tuple[dict[str, Any], Any]] = []
    if op.get("pivot"):
        if len(spec) != 1:
            raise OpError("pivot のときは metrics を 1 つにしてください")
        if not gb:
            raise OpError("pivot には group_by（行にする列）が要ります")
        pc = _col(t, op["pivot"])
        if any(c["letter"] == pc["letter"] for c in gb):
            raise OpError(f"pivot の列「{_head(pc)}」は group_by と別の列にしてください")

        def key(row: dict[str, Any], letter: str = pc["letter"]) -> str:
            v = row["c"].get(letter, "")
            return v if v.strip() else ""

        present = list(dict.fromkeys(key(row) for row in data))
        if len(present) > _PIVOT_MAX:
            raise OpError(f"pivot の列「{_head(pc)}」の値が {len(present)} 種類あります（横に並べられるのは {_PIVOT_MAX} "
                          "種類まで）。group_by に入れて縦に出してください")
        first = op.get("pivot_order") or []
        if not isinstance(first, list):
            raise OpError("pivot_order は値の並び（リスト）で渡してください")
        values = list(dict.fromkeys([_s(v) for v in first] + present))
        row_total = spec[0]["fn"] in ("count", "sum")
        taken = set(heads) | ({_TOTAL} if row_total else set())
        for v in values:
            label = v or _BLANK
            while label in taken:
                label += "（値）"
            taken.add(label)
            heads.append(label)
            srcs.append(spec[0]["src"])
            value_cols.append((spec[0], lambda rows, v=v, key=key: [x for x in rows if key(x) == v]))
        if row_total:
            heads.append(_TOTAL)
            srcs.append(None)
            value_cols.append((spec[0], list))
    else:
        if op.get("pivot_order"):
            raise OpError("pivot_order は pivot と一緒に渡してください")
        for m in spec:
            heads.append(m["head"])
            srcs.append(m["src"])
            value_cols.append((m, list))
        twice = next((h for i, h in enumerate(heads) if h in heads[:i]), None)
        if twice is not None:
            raise OpError(f"結果に同じ見出し「{twice}」が 2 つできます（metrics の as で別の名前にしてください）")

    def line(keys: list[str], rows: list[dict[str, Any]]) -> list[str]:
        return keys + [_calc(m, pick(rows)) for m, pick in value_cols]

    out_rows = [line(list(kv), rows) for kv, rows in groups.items()]
    by = _s(op.get("sort_by")).strip()
    if by:
        if by not in heads:
            raise OpError(f"sort_by「{by}」は結果の見出しにありません（結果の見出し: {'・'.join(heads)}）")
        at, desc = heads.index(by), bool(op.get("desc"))

        def cmp(x: list[str], y: list[str]) -> int:
            d = _cmp_vals(x[at], y[at])
            return d if (not desc or not x[at].strip() or not y[at].strip()) else -d  # 空は降順でも最後

        out_rows.sort(key=functools.cmp_to_key(cmp))
    elif op.get("desc"):
        raise OpError("desc は sort_by（結果の見出し）と一緒に渡してください")
    if op.get("total"):  # 並べた後で一番下に足す。値は数える行の全体から計算する（平均の平均にしない）
        if not gb:
            raise OpError("total は group_by があるときだけ付けられます（group_by の無い集計はその行が全体の値です）")
        out_rows.append(line([_TOTAL] + [""] * (len(gb) - 1), data))
    res = {"sheet": to_sheet, "header_row": 1, **({"left_out": left} if left else {}),
           "columns": [{"letter": _letter(i + 1), "header": h, **({"src": s} if s else {})}
                       for i, (h, s) in enumerate(zip(heads, srcs))],
           "rows": [{"r": 2 + i, "c": {_letter(j + 1): v for j, v in enumerate(vals) if v != ""}}
                    for i, vals in enumerate(out_rows)]}
    t["extra_sheets"] = list(t.get("extra_sheets") or []) + [res]
    if skipped:
        log.info("table_ops: aggregate did not count %d section/subtotal row(s)", len(skipped))
        t["not_counted"] = skipped


# ---------------------------------------------------------------- 当てる

def _op_lookup(t: dict[str, Any], op: dict[str, Any]) -> None:
    from . import table_lookup  # table_lookup がこのモジュールの部品を使うので、ここで読む

    table_lookup.apply_lookup(t, op)


_OPS = {
    "create_table": _op_create_table,
    "lookup": _op_lookup,
    "add_column": _op_add_column,
    "delete_column": _op_delete_column,
    "rename_column": _op_rename_column,
    "move_column": _op_move_column,
    "add_rows": _op_add_rows,
    "delete_rows": _op_delete_rows,
    "move_rows": _op_move_rows,
    "sort": _op_sort,
    "set_cells": _op_set_cells,
    "fill": _op_fill,
    "dedupe": _op_dedupe,
    "aggregate": _op_aggregate,
}


def apply(table: dict[str, Any], ops: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """ops を順に当てた新しい表と、飛ばした op の一覧 [{"op": op, "reason": 文}] を返す。
    入力の表は変えない。1 つの op は全部当たるか何も当たらないか。"""
    t = _norm(table)
    failures: list[dict[str, Any]] = []
    for key in row_notes.TRANSIENT:
        t.pop(key, None)
    for op in ops or []:
        name = op.get("op") if isinstance(op, dict) else None
        fn = _OPS.get(name or "")
        if fn is None:
            reason = f"知らない op「{name}」です（使える op: {'・'.join(_OPS)}）"
            log.warning("table_ops: skipped %r: %s", name, reason)
            failures.append({"op": op, "reason": reason})
            continue
        work = copy.deepcopy(t)
        try:
            fn(work, op)
        except OpError as e:
            log.warning("table_ops: skipped %s: %s", name, e)
            failures.append({"op": op, "reason": str(e), **({"layout": True} if isinstance(e, LayoutRefused) else {})})
            continue
        except Exception as e:  # noqa: BLE001 — 部品の誤りでも残りの op は当てる（黙らない）
            log.warning("table_ops: %s failed unexpectedly: %r", name, e, exc_info=True)
            failures.append({"op": op, "reason": f"内部の誤りで当てられませんでした: {e!r}"})
            continue
        gone = len(t["rows"]) - len(work["rows"])
        if name in ("delete_rows", "dedupe") and gone > 0:  # 消えた行の数は道具が数える
            work["removed"] = list(work.get("removed") or []) + [{"what": _describe_one(op), "rows": gone}]
        wrote = row_notes.formula_shapes(op)
        if wrote:
            work["wrote_formulas"] = list(work.get("wrote_formulas") or []) + wrote
        t = work
    return t, failures


def _cells(table: dict[str, Any]) -> dict[str, str]:
    t = _norm(table)
    out = {f"{c['letter']}{t['header_row']}": c["header"] for c in t["columns"] if c["header"] != ""}
    for row in t["rows"]:
        for k, v in row["c"].items():
            if v != "":
                out[f"{k}{row['r']}"] = v
    return out


def cell_writes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, str]:
    """値の変わったセル（見出しの行を含む）。消えたセルは ""。"""
    a, b = _cells(before), _cells(after)
    out = {k: v for k, v in b.items() if a.get(k) != v}
    out.update({k: "" for k in a if k not in b})
    return dict(sorted(out.items(), key=lambda kv: (int(_ADDR.match(kv[0]).group(2)), _num(_ADDR.match(kv[0]).group(1)))))


# ---------------------------------------------------------------- 人に見せる要約


def _cn(x: Any) -> str:
    return _s(x.get("col") if isinstance(x, dict) else x)


def _describe_metric(m: dict[str, Any]) -> str:
    if m.get("as"):
        return _s(m["as"])
    prod = m.get("product")
    of = "×".join(map(_s, prod)) if isinstance(prod, list) else _cn(m)
    return f"{of + 'の' if of else ''}{_FN_NAME.get(_s(m.get('fn')), _s(m.get('fn')))}"


def _describe_one(op: dict[str, Any]) -> str:
    name = op.get("op")
    if name == "lookup":
        from . import table_lookup

        return table_lookup.describe(op)
    if name == "create_table":
        return f"表を作る（列 {'・'.join(map(_s, op.get('columns') or []))}、{len(op.get('rows') or [])} 行）"
    if name == "add_column":
        where = f"「{_s(op.get('after'))}」の右に" if op.get("after") else "右端に"
        return f"列「{_s(op.get('header'))}」を{where}足す"
    if name == "delete_column":
        return f"列「{_s(op.get('col'))}」を消す"
    if name == "rename_column":
        return f"列「{_s(op.get('col'))}」の見出しを「{_s(op.get('header'))}」にする"
    if name == "move_column":
        return f"列「{_s(op.get('col'))}」を {_s(op.get('to'))} へ移す"
    if name == "add_rows":
        at = f"{_s(op.get('at'))} 行目に" if op.get("at") else "末尾に"
        return f"{len(op.get('rows') or [])} 行を{at}足す"
    if name in ("delete_rows", "move_rows"):
        verb = "消す" if name == "delete_rows" else f"{_s(op.get('to'))} へ移す"
        if op.get("where"):
            w = op["where"]
            return f"「{_cn(w)}」が {_s(w.get('op') or '=')} {_s(w.get('value'))} の行を{verb}"
        return f"{'・'.join(map(_s, op.get('rows') or []))} 行目を{verb}"
    if name == "sort":
        parts = []
        order = op.get("order") or {}
        seen = set()
        for k in op.get("keys") or []:
            c = _cn(k)
            seen.add(c)
            if c in order:
                parts.append(f"{c}（{'→'.join(map(_s, order[c]))}）")
            else:
                parts.append(c + ("（降順）" if isinstance(k, dict) and k.get("desc") else ""))
        parts += [f"{c}（{'→'.join(map(_s, v))}）" for c, v in order.items() if _s(c) not in seen]
        return "並べ替え: " + "、".join(parts)
    if name == "set_cells":
        cells = op.get("cells") or {}
        head = "・".join(list(map(_s, cells))[:5]) + (" ほか" if len(cells) > 5 else "")
        return f"セルを直す（{head}）"
    if name == "fill":
        what = f"式 {_s(op.get('formula'))}" if op.get("formula") else f"「{_s(op.get('value'))}」"
        return f"列「{_s(op.get('col'))}」に{what}を入れる"
    if name == "dedupe":
        keys = op.get("key_cols") or []
        keys = [keys] if isinstance(keys, str) else keys
        note = f"、まとめた先を「{_s(op.get('note_col'))}」に書く" if op.get("note_col") else ""
        return f"{'・'.join(map(_s, keys))} が同じ行を 1 行にまとめる{note}"
    if name == "aggregate":
        gb = op.get("group_by") or []
        gb = [gb] if isinstance(gb, str) else gb
        ms = "・".join(_describe_metric(m) for m in op.get("metrics") or [] if isinstance(m, dict))
        by = f"{'・'.join(map(_s, gb))}ごとに" if gb else "全体で"
        extras = []
        if op.get("pivot"):
            extras.append(f"{_s(op['pivot'])}を列にする")
        if op.get("sort_by"):
            extras.append(f"{_s(op['sort_by'])}の{'降順' if op.get('desc') else '昇順'}")
        if op.get("total"):
            extras.append("合計の行を付ける")
        tail = f"（{'・'.join(extras)}）" if extras else ""
        return f"{by}{ms}を集計してシート「{_s(op.get('to_sheet'))}」に出す{tail}"
    return f"{name}"


def describe(ops: list[dict[str, Any]]) -> str:
    """人に見せる 1〜数行の要約（履歴・会話に出す）。"""
    lines = [_describe_one(op) if isinstance(op, dict) else _s(op) for op in ops or []]
    return "\n".join(lines) if lines else "（操作なし）"


OPS_DOC = """\
表の操作（op）。`ops` に JSON の並びで渡すと上から順に当たる。失敗した op は飛ばして残りを当てる。
列は見出し（完全一致）か列の文字（"B"・"B列"）で指す。行番号は Excel の行（見出しの行の下から）。
行や列の並びを変える op の後は行番号・列の文字が振り直される。後ろの op はその振り直した番号で指す
（同じ op の中の行番号は、その op の前の番号）。値は文字で書く。

- create_table {sheet?, columns: [見出し…], rows?: [[値…]…]} — 空の表から作る（表があれば断る）
  例 {"op":"create_table","columns":["氏名","課","役職"],"rows":[["山田","企画","課長"]]}
- add_column {header, after?, values?: {行番号|"*": 値}} — 列を足す（after が無ければ右端）
  例 {"op":"add_column","header":"備考","after":"役職","values":{"*":""}}
- delete_column {col} ／ rename_column {col, header} ／ move_column {col, to}
  move_column の to は移した後の位置（列の文字、または今その位置にある列の見出し）
  例 {"op":"move_column","col":"役職","to":"A"}
- add_rows {rows: [[値…]] | [{見出し: 値}], at?} — 行を足す（at が無ければ末尾・at はその行番号の前に入れる）
- delete_rows {rows: [行番号…]} か {where: {col, op, value}} — op は = != contains not_contains empty not_empty < <= > >=
  例 {"op":"delete_rows","where":{"col":"状態","op":"=","value":"退職"}}
  行を消す・絞り込むだけの依頼に、頼まれていない並べ替えを足さない（残る行は元の順のまま）。to_sheet の名前は中身に合わせる
  （並べ替えていない結果を「並べ替え」と呼ばない）。消えた行の数は自分で数えず、返りの removed の数をそのまま言う
- move_rows {rows: [行番号…] | where, to: 行番号|"top"|"bottom"} — 指した行を to の行の前へ
- sort {keys: [{col, desc?}], order?: {col: [値の並び]}} — 並べ替え（安定）。order の列は並びの順（並びに無い値は後ろ・
  並びの語を含む値も拾う）。数は数として比べ、空は最後。区切り（■などで始まる 1 欄だけの行）・小計・合計・注記の行は元の位置の
  まま、その間の行どうしを並べる（返りの kept_in_place の文を利用者に伝える。通して並べたいと言われたら先にその行を消す op を入れる）
  例（課を 本体→企画→共創→支援 の順、同じ課では 室長・統括課長 を先頭）:
  {"op":"sort","keys":[{"col":"課"},{"col":"役職"}],"order":{"課":["本体","企画","共創","支援"],"役職":["室長","統括課長"]}}
- set_cells {cells: {"B3": 値}} — セルを直す（見出しの行の番地なら見出しを直す・無い行は作る）
- fill {col, value | formula, rows?|where?} — 列の全行（または指した行）に値か式を入れる。式は行番号を {r} で書く
  例 {"op":"fill","col":"字数","formula":"=LEN(B{r})"}
- dedupe {key_cols: [列…], merge?: {列: "join"|"first"}, sep?, note_col?, note?} — key_cols が同じ行を最初の行へまとめる。
  join は値を sep（既定 ／）でつなぐ・first（既定）は最初の空でない値。note_col（無ければ右端に作る）に note を書く。
  note の {n} はまとめた行数・{rows} は元の行番号・{見出し} はまとめて消えた行のその列の値（残した行と違うもの）
  例（兼務を 1 行に・備考に兼務先）: {"op":"dedupe","key_cols":["氏名"],"merge":{"課":"first"},"note_col":"備考","note":"兼務: {課}"}
- lookup {sheet? | path?, key: 列 | [列…], from_key?, take?: [見出し… | {col, as}], mark?: {col, value}, missing?, overwrite?,
  header_row?} — ほかの表（同じブックの別シートは sheet・別のブックはフルパスを path〈xlsx・xlsm。読むだけ〉）と突き合わせて、
  相手の列を持ってくる（take）・相手に無い行に印を書く（mark）。値は道具が相手から写すので、自分で書き写さない・作らない。
  key はこの表の列、from_key は相手の列（同じ見出しなら省く）。全角半角・空白・大文字小文字は同じとみなし、先頭の 0 は区別する。
  一致が 1 行も無ければ何も書かずに断る。相手で値が割れる行は空のまま。前からある違う値は overwrite: true でなければ残す。
  mark の文字は前からある値の後ろに「／」で足す。missing は相手に無い行の空の欄に入れる文字。
  返りの lookups に一致・相手に無い行・空のままの行の数と行番号が出る。数と行番号はそのまま利用者に伝える。
  例（店舗マスタから店長と地域を持ってくる）: {"op":"lookup","sheet":"店舗マスタ","key":"店舗","take":["店長","地域"]}
  例（相手に無い行に印）: {"op":"lookup","path":"C:/data/staff.xlsx","key":"社員番号","mark":{"col":"備考","value":"名簿に無い"}}
  相手に無い行だけを別のシートに出すには、mark の後ろに delete_rows {where: {col: 印の列, op: "not_contains", value: 印の文字}} を置き、
  その op に to_sheet を付ける（元のシートは変わらない）
- aggregate {group_by: [列…], metrics: [{col? | product?: [列…], fn: count|sum|avg|min|max, as?}], to_sheet,
  sort_by?, desc?, total?, pivot?, pivot_order?} — 集計を新しいシートの表にする（返りの表の extra_sheets に入る。元の表は変えない）
  例 {"op":"aggregate","group_by":["課"],"metrics":[{"fn":"count"}],"to_sheet":"課ごとの人数"}
  - 区切り・小計・合計・注記と見た行（並べ替えで動かさない行と同じ見分け）は数えない。返りに not_counted があれば、その文を利用者に伝える
  - product は行ごとに掛けてから集める（売上＝数量×単価の合計）。as は結果の見出し。掛ける列に数でない値がある行があれば断る
  - sort_by は結果の見出し（desc: true で多い順）。total: true は一番下に「合計」の行（数える行の全体で計算。平均は全行の平均）
    例 {"op":"aggregate","group_by":["店舗"],"metrics":[{"col":"数量","fn":"sum"},{"product":["数量","単価"],"fn":"sum","as":"売上"}],
    "sort_by":"売上","desc":true,"total":true,"to_sheet":"店舗ごと"}
  - pivot はその列の値を横の見出しにする（内訳を列で出す・クロス集計）。metrics は 1 つ。count と sum は右端に「合計」の列が付く。
    pivot_order で横の並び。例 {"op":"aggregate","group_by":["課"],"pivot":"役職","metrics":[{"fn":"count"}],"total":true,"to_sheet":"課と役職"}
  - 集計の値は計算した結果の値で、式ではない（元の表を直しても追随しない）。返事でそう言う
  - 返りに duplicates_counted（全部の列が同じ行を数えた）があれば、その文を利用者に伝える。まとめて数えると言われたら dedupe を先に置く
  - 出した集計を「多い順に」「合計の行も」「内訳も」と直すときは、元の表への同じ集計に指定を足して、同じ to_sheet で呼び直す（この道具が足して
    その後変わっていないシートは同じ名前で作り直す。人が直した・保存し直したシートは断るので、そのときは別の to_sheet）

表に keep_layout が付いている（人が開いたブック）ときは、元のシートの並びは変えない。
並びを変える op（sort・delete_rows・move_rows・dedupe・move_column・delete_column・途中への add_column／add_rows）が
1 つでも入った回は、その回の ops を全部、同じブックの新しいシート（値の一覧・見出しは 1 行目）に当てる。元のシートは変えない。
新しいシートの名前は並びを変える op の to_sheet（無ければ「元の名前_並べ替え」か「元の名前_作り直し」。あれば (2)…）。
前に出した並びを直す依頼（「同じ年の中は…の順で」「…を先頭に」）は、条件を足した ops を元の表に当てて、前のシートの名前を
to_sheet に指定する（変わっていなければ同じシートを作り直す。作り直したら返事でそう言う）。
例 {"op":"sort","keys":[{"col":"受付日","desc":true}],"to_sheet":"新しい順"}
返りに source_unchanged があれば、返事では必ず「元は変えていない。結果は値の一覧で、式や書式は付かない。非表示の行や列も出る」と伝える。
返りに source_changed があるときは「元は変えていない」と言わず、source_changed の文（書き換えたセルと前の値・控えの場所）をそのまま伝える。
新しいシートはこの道具では続けて直せない（直すときは、元の表に対して条件を足した ops をもう一度まとめて呼ぶ）。そのシートを作った op は
返りの sheet_ops と盤の「この道具が足したシートと、作った op」に出る。覚えで組み直さず、その op をそのまま先に並べて今回の分だけ足す。
返りに order_check があれば、利用者が頼んだ並べ替えかを見直してから返事をする。
書けるのは開いているシートだけで、この道具が足したシートは直せない。足したシートに列や値を足すつもりで set_cells・add_column などを
呼ぶと元のシートに当たるので、呼ばない（できないと伝える）。
元のシートに値を書くとき（set_cells・fill・rename_column・右端への add_column・末尾への add_rows・lookup）は、利用者が元のシートの書き換えを
頼んだときだけ、道具の引数に sheet="開いているシートの名前" を付けて呼ぶ（無ければ何も書かずに断る）。
並びを変える op を入れない回に分けて呼ぶ。aggregate の結果も同じブックの新しいシートになる（同じ名前のシートは上書きしない。作り直すのは、
この道具が足してその後変わっていないシートを同じ名前で指したときだけ）。
返りに formula_over_subtotals があれば（書いた範囲の式が小計の行も集めている）、その文を利用者に伝える。利用者の依頼がデータだけの合計なら、
データの行だけを指す式に直してもう一度呼ぶ。
同じ ops の中で fill した式は、後の並べ替え・行の削除で行番号が振り直される。前の回に入れた式のある表を
並べ替えたいときは、先に式の列を値に直す（fill value）か、並べ替えてから fill し直す。
"""
