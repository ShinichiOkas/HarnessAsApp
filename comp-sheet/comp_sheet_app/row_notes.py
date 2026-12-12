"""行の扱いで利用者に言うこと（道具が数えた値）と、並べ替えで動かさない行（区切り・小計・注記）の見分け。

- 消えた行の数は専門家に数えさせず、`table_ops.apply` が op ごとに控えた数から言う。
- 区切り・小計・注記の行は元の位置に置いたまま、その間のデータの行どうしで並べる。
- 集計が完全に同じ行をそのまま数えたら、そう言う。
- 集計は区切り・小計・注記の行をデータとして数えず、外した行の数を言う。この回に書いた範囲の式が小計の行を含めばそう言う。
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Callable

log = logging.getLogger("comp_sheet.row_notes")

_MARKS = "■□●○◆◇▼▽▶▷★☆※【〔《≪＜"  # 区切り・注記の行の書き出し
_TOTALS = ("小計", "中計", "合計", "総計", "総合計", "累計", "計")  # 小計の行の欄（字まで同じ）
_TOTAL_TAILS = ("の小計", "の合計", "の計", " 小計", " 合計", " 計", "小計")
_LABELS_MAX = 6  # 会話の行に並べる、動かさなかった行の数


def _text(v: Any) -> str:
    return str(v if v is not None else "").strip()


def structural_label(row: dict[str, Any], columns: int) -> str:
    """区切り・小計・注記の行ならその見出しの字、データの行なら ""。
    区切り・注記は、3 列以上の表で欄が 1 つだけ埋まり、その字が印で始まる行。小計は、欄の字が小計の語の行。"""
    filled = [t for t in (_text(v) for v in (row.get("c") or {}).values()) if t]
    if not filled:
        return ""
    if columns >= 3 and len(filled) == 1 and filled[0][0] in _MARKS:
        return filled[0]
    for t in filled:
        n = unicodedata.normalize("NFKC", t)
        if len(n) <= 20 and (n.replace(" ", "") in _TOTALS or n.endswith(_TOTAL_TAILS)):
            return t
    return ""


def sort_between(rows: list[dict[str, Any]], columns: int, key: Callable[[dict[str, Any]], Any]
                 ) -> tuple[list[dict[str, Any]], list[str]]:
    """区切り・小計・注記の行を元の位置に残し、その間の行だけを `key` で並べる。返りは (行, 残した行の見出し)。"""
    out: list[dict[str, Any]] = []
    block: list[dict[str, Any]] = []
    kept: list[str] = []
    for row in rows:
        label = structural_label(row, columns)
        if label:
            out += sorted(block, key=key)
            block = []
            out.append(row)
            kept.append(label)
        else:
            block.append(row)
    return out + sorted(block, key=key), kept


def kept_note(after: dict[str, Any]) -> str:
    kept = list(dict.fromkeys(after.get("kept_in_place") or []))
    if not kept:
        return ""
    names = "".join(f"「{k}」" for k in kept[:_LABELS_MAX]) + ("ほか" if len(kept) > _LABELS_MAX else "")
    return (f"区切り・小計・注記と見た行 {names} は元の位置のまま、その間の行どうしで並べました"
            "（全体を通して並べるなら、その行を外すように言ってください）")


def removed_note(after: dict[str, Any], rows_before: int) -> str:
    """消えた行の数（1 行も消えていなければ ""）。"""
    got = list(after.get("removed") or [])
    if not got:
        return ""
    total = sum(int(g["rows"]) for g in got)
    rows_after = len(after.get("rows") or [])
    # 同じ回で行を足した（または表を作った）なら前後の行数は引き算にならないので、前後を分けて言う
    span = f"{rows_before} 行 → {rows_after} 行" if rows_before - total == rows_after else f"この回の後の表は {rows_after} 行"
    if len(got) == 1:
        return f"実際に消えた行は {total} 行（{span}）"
    inner = "／".join(f"{g['what']} → {g['rows']} 行" for g in got)
    return f"実際に消えた行は合わせて {total} 行（{span}。内訳: {inner}）"


def note_duplicates_counted(t: dict[str, Any]) -> None:
    """集計の元の行に、全部の列が同じ行があれば控える（数え方は変えない）。"""
    columns = [c["letter"] for c in t.get("columns") or []]
    seen: set[tuple[str, ...]] = set()
    extra = 0
    for row in t.get("rows") or []:
        values = tuple(_text((row.get("c") or {}).get(c)) for c in columns)
        if not any(values) or structural_label(row, len(columns)):
            continue
        extra += values in seen
        seen.add(values)
    if extra:
        log.info("aggregate counted %d rows identical to another row", extra)
        t["duplicates_counted"] = extra


def duplicate_note(after: dict[str, Any]) -> str:
    extra = int(after.get("duplicates_counted") or 0)
    if not extra:
        return ""
    return (f"全部の列が同じ行が余分に {extra} 行あり、そのまま数えています"
            "（1 件にまとめて数え直すこともできます）")


def data_rows(t: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """集計に数える行と、数えない行（区切り・小計・注記。見分けは並べ替えと同じ）の見出し。"""
    n = len(t.get("columns") or [])
    data: list[dict[str, Any]] = []
    skipped: list[str] = []
    for row in t.get("rows") or []:
        label = structural_label(row, n)
        if label:
            skipped.append(label)
        else:
            data.append(row)
    return data, skipped


def _short(label: str) -> str:
    return label if len(label) <= 30 else label[:30] + "…"


def not_counted_note(after: dict[str, Any]) -> str:
    got = [_short(x) for x in after.get("not_counted") or []]
    if not got:
        return ""
    kinds = list(dict.fromkeys(got))
    names = "".join(f"「{k}」" + (f" {got.count(k)} 行" if got.count(k) > 1 else "") for k in kinds[:_LABELS_MAX])
    names = names.replace("」 ", "」") + ("ほか" if len(kinds) > _LABELS_MAX else "")
    return (f"集計では、区切り・小計・注記と見た {len(got)} 行を数えていません（{names}）。"
            "この中にデータの行があれば、見出しに使っている字を直してから集計し直します")


# ---------------------------------------------------------------- 小計の行を含む範囲の式

_WRITES = ("create_table", "add_column", "add_rows", "set_cells", "fill")  # 式を書ける op
_OVER = re.compile(r"(?<![A-Z0-9_.])(SUM|AVERAGE|COUNTA|COUNT|MIN|MAX|SUBTOTAL)\(")  # 範囲をそのまま集める関数
_CELLS = re.compile(r"(?<![A-Z0-9_.!:$])\$?([A-Z]{1,3})\$?(\d+):\$?([A-Z]{1,3})\$?(\d+)(?![A-Z0-9_(!])")
_WHOLE = re.compile(r"(?<![A-Z0-9_.!:$])\$?([A-Z]{1,3}):\$?([A-Z]{1,3})(?![A-Z0-9_(!])")
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?%?$")
_SHOWN = 3


def _shape(formula: str) -> str:
    """行番号の振り直しで変わらない形（参照を # にする）。"""
    return re.sub(r"\$?[A-Z]{1,3}\$?\d+", "#", formula.upper().replace("{R}", "1").replace(" ", ""))


def formula_shapes(op: dict[str, Any]) -> list[str]:
    """op が書く式の形。"""
    if op.get("op") not in _WRITES:
        return []
    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str) and v.strip().startswith("="):
            found.append(_shape(v.strip()))

    walk(op)
    f = _text(op.get("formula"))
    if op.get("op") == "fill" and f and not f.startswith("="):
        found.append(_shape("=" + f))
    return found


def _column_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def _collected(formula: str) -> list[tuple[str, int, int, int, int]]:
    """集める関数のかっこの中にある同じシートの範囲を (関数, 左の列, 右の列, 上の行, 下の行) で返す。"""
    f = re.sub(r'"[^"]*"', '""', formula).upper()
    out: list[tuple[str, int, int, int, int]] = []
    for m in _OVER.finditer(f):
        depth, end = 1, m.end()
        while end < len(f) and depth:
            depth += {"(": 1, ")": -1}.get(f[end], 0)
            end += 1
        args = f[m.end():end]
        for a, r1, b, r2 in _CELLS.findall(args):
            c1, c2 = sorted((_column_number(a), _column_number(b)))
            lo, hi = sorted((int(r1), int(r2)))
            out.append((m.group(1), c1, c2, lo, hi))
        for a, b in _WHOLE.findall(args):
            c1, c2 = sorted((_column_number(a), _column_number(b)))
            out.append((m.group(1), c1, c2, 0, 10**9))
    return out


def _is_collected(fn: str, value: str) -> bool:
    """その関数がこのセルの値を計算に入れるか。"""
    if not value:
        return False
    if fn == "SUBTOTAL" and value.upper().startswith("=SUBTOTAL("):
        return False  # Excel は SUBTOTAL どうしを二重に数えない
    return fn in ("COUNTA", "SUBTOTAL") or value.startswith("=") or bool(_NUMBER.match(value.replace(",", "")))


def formula_note(after: dict[str, Any]) -> str:
    """この回に書いた範囲の式が、小計の行の値も集めていれば言う（式は直さない）。"""
    shapes = set(after.get("wrote_formulas") or [])
    if not shapes:
        return ""
    n = len(after.get("columns") or [])
    rows = after.get("rows") or []
    structural = [(row, label) for row in rows if (label := structural_label(row, n))]
    if not structural:
        return ""
    bad: list[tuple[str, list[str]]] = []
    for row in rows:
        for letter, value in (row.get("c") or {}).items():
            if not (str(value).startswith("=") and _shape(str(value)) in shapes):
                continue
            hit: list[str] = []
            for fn, c1, c2, lo, hi in _collected(str(value)):
                for other, label in structural:
                    if other is row or not lo <= other["r"] <= hi:
                        continue
                    if any(c1 <= _column_number(k) <= c2 and _is_collected(fn, _text(v))
                           for k, v in (other.get("c") or {}).items()):
                        hit.append(f"{other['r']} 行目「{_short(label)}」")
            if hit:
                bad.append((f"{letter}{row['r']}", list(dict.fromkeys(hit))))
    if not bad:
        return ""
    log.warning("range formula(s) collect subtotal rows: %s", ", ".join(a for a, _ in bad))
    cells = "・".join(a for a, _ in bad[:_SHOWN]) + (f" ほか（合わせて {len(bad)} 個）" if len(bad) > _SHOWN else "")
    first = bad[0][1]
    lines = "・".join(first[:_SHOWN]) + ("ほか" if len(first) > _SHOWN else "")
    return (f"{cells} の式の範囲に小計・合計の行（{lines}）が入っていて、その行の値も計算に入ります"
            "（小計・合計なら二重になります。データの行だけを指す範囲に直せます）")


def notes(after: dict[str, Any], rows_before: int) -> dict[str, str]:
    """道具の返りに足す欄（言うことのある物だけ）。"""
    got = {"removed": removed_note(after, rows_before), "kept_in_place": kept_note(after),
           "duplicates_counted": duplicate_note(after), "not_counted": not_counted_note(after),
           "formula_over_subtotals": formula_note(after)}
    return {k: v for k, v in got.items() if v}


TRANSIENT = ("removed", "kept_in_place", "duplicates_counted", "not_counted", "wrote_formulas")  # `apply` のはじめに外す、前の回の控え
