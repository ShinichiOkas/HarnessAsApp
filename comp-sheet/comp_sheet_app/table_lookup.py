"""op `lookup`: ほかの表と突き合わせて、相手の列を持ってくる・相手に無い行に印を付ける（純粋な部分）。

相手の表は `LookupOp.source`（`sources.attach` が読んで付ける。op の欄には置かないので、呼び手は値を持ち込めず、
op の控え〈`derived_ops`〉に相手の表が書き出されることもない）。値は相手の表の文字をそのまま写すだけで、無い行・
相手で値が割れる行は空のままにする。数えた結果は `LookupOp.report` に残す。
"""

from __future__ import annotations

import logging
import unicodedata
from typing import Any

from .table_ops import OpError, _col, _next_letter, _put, _s

log = logging.getLogger(__name__)

LIST_MAX = 20  # 返りに載せる「相手に無い行」の数
MARK = "相手に無し"
SEP = "／"


class LookupOp(dict):
    """読んだ相手の表を持つ op。dict の中身は呼び手が書いた欄だけ。"""

    source: dict[str, Any] | None = None  # {"label", "columns": [{"letter","header"}], "rows": [{列の文字: 値}]}
    source_error: str = ""
    report: dict[str, Any] | None = None


def norm_key(v: Any) -> str:
    """突き合わせの鍵: 全角半角・大文字小文字・空白の違いは同じとみなす。先頭の 0 は落とさない。"""
    return "".join(unicodedata.normalize("NFKC", _s(v)).split()).casefold()


def _names(x: Any) -> list[str]:
    return [_s(v) for v in (x if isinstance(x, list) else [x]) if _s(v).strip()]


def _src_col(src: dict[str, Any], ref: Any) -> dict[str, Any]:
    try:
        return _col(src, ref)
    except OpError:
        have = "・".join(c["header"] for c in src["columns"] if c["header"])
        raise OpError(f"{src['label']} に列「{_s(ref)}」はありません（列: {have}）") from None


def reports(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """当てた lookup の数え（道具の返りの lookups）。断られた op の分は無い。"""
    return [op.report for op in ops if isinstance(op, LookupOp) and op.report]


def apply_lookup(t: dict[str, Any], op: dict[str, Any]) -> None:
    if isinstance(op, LookupOp):
        op.report = None  # 前の回（写しへの当て直しの前）の数えを残さない
    if not isinstance(op, LookupOp):
        raise OpError("相手の表を読めていません")
    if op.source_error:
        raise OpError(op.source_error)
    src = op.source
    if not src:
        raise OpError("相手の表を読めていません")
    keys = _names(op.get("key"))
    if not keys:
        raise OpError("key（突き合わせる列の見出し）を渡してください")
    from_keys = _names(op.get("from_key")) or keys
    if len(from_keys) != len(keys):
        raise OpError("key と from_key の数が合いません")
    mark = op.get("mark")
    if mark is not None and not (isinstance(mark, dict) and _s(mark.get("col")).strip()):
        raise OpError("mark は {\"col\": 印を書く列, \"value\": 書く文字} で渡してください")
    takes = []
    for item in op.get("take") if isinstance(op.get("take"), list) else _names(op.get("take")):
        ref = item.get("col") if isinstance(item, dict) else item
        col = _src_col(src, ref)
        head = (_s(item.get("as")).strip() if isinstance(item, dict) else "") or col["header"]
        takes.append((col["letter"], head))
    if not takes and mark is None:
        raise OpError("take（持ってくる列）か mark（相手に無い行の印）を渡してください")

    my = [_col(t, k)["letter"] for k in keys]
    theirs = [_src_col(src, k)["letter"] for k in from_keys]
    index: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in src["rows"]:
        k = tuple(norm_key(row.get(x)) for x in theirs)
        if any(k):
            index.setdefault(k, []).append(row)

    found: list[tuple[dict[str, Any], list[dict[str, Any]] | None]] = []
    no_key = 0
    for row in t["rows"]:
        k = tuple(norm_key(row["c"].get(x)) for x in my)
        if not any(k):
            no_key += 1  # 空行・区切りの行は触らない
            continue
        found.append((row, index.get(k)))
    if not any(hits for _, hits in found):
        mine = "、".join([SEP.join(_s(r["c"].get(x)) for x in my) for r, _ in found][:3]) or "（空）"
        other = "、".join([SEP.join(_s(r.get(x)) for x in theirs) for r in src["rows"]][:3]) or "（空）"
        raise OpError(f"一致する行が 1 つもないので何も書きません。突き合わせる列を確かめてください（この表の{'・'.join(keys)}: {mine} ／ "
                      f"{src['label']} の{'・'.join(from_keys)}: {other}）")

    def target(head: str) -> str:
        hit = next((c for c in t["columns"] if c["header"] == head), None)
        if hit is None:
            try:
                hit = _col(t, head)
            except OpError:
                hit = {"letter": _next_letter(t), "header": head}
                t["columns"].append(hit)
        if hit["letter"] in my:
            raise OpError(f"突き合わせに使う列「{hit['header']}」には書けません（as で別の見出しにしてください）")
        return hit["letter"]

    cols = [(s, target(head), head) for s, head in takes]
    mark_col = target(_s(mark["col"]).strip()) if mark is not None else ""
    mark_value = (_s(mark.get("value")) or MARK) if mark is not None else ""
    missing = _s(op.get("missing"))
    overwrite = bool(op.get("overwrite"))
    rep: dict[str, Any] = {"from": src["label"], "matched": 0, "unmatched": 0, "unmatched_rows": [], "ambiguous": 0,
                           "ambiguous_rows": [], "no_key": no_key, "kept": 0, "formula_like": 0, "marked": 0,
                           "take": [h for _, _, h in cols], "mark": mark_value, "keys": keys}

    def write(row: dict[str, Any], letter: str, v: str) -> None:
        cur = _s(row["c"].get(letter))
        if cur and cur != v and not overwrite:
            rep["kept"] += 1
            return
        _put(row, letter, v)

    for row, hits in found:
        shown = {"row": row["r"], "key": SEP.join(_s(row["c"].get(x)) for x in my)}
        if not hits:
            rep["unmatched"] += 1
            if len(rep["unmatched_rows"]) < LIST_MAX:
                rep["unmatched_rows"].append(shown)
            if missing:
                for _, letter, _h in cols:
                    if not _s(row["c"].get(letter)):
                        _put(row, letter, missing)
            if mark_col:
                cur = _s(row["c"].get(mark_col))
                if mark_value not in cur.split(SEP):  # 前からある備考は消さずに後ろへ足す
                    _put(row, mark_col, cur + SEP + mark_value if cur else mark_value)
                    rep["marked"] += 1
            continue
        if len({tuple(_s(h.get(s)) for s, _, _h in cols) for h in hits}) > 1:
            rep["ambiguous"] += 1  # 相手に同じ鍵が違う値で複数ある。どれかを選ばない
            if len(rep["ambiguous_rows"]) < LIST_MAX:
                rep["ambiguous_rows"].append(shown)
            continue
        rep["matched"] += 1
        for s, letter, _h in cols:
            v = _s(hits[0].get(s))
            if v.startswith("=") and len(v) > 1:
                rep["formula_like"] += 1  # 相手の文字が式として書き込まれないようにする
                continue
            if v:
                write(row, letter, v)
    t["columns"].sort(key=lambda c: (len(c["letter"]), c["letter"]))
    if rep["ambiguous"] or rep["formula_like"]:
        log.warning("lookup: %d row(s) left blank (conflicting duplicates in %s), %d value(s) like a formula not copied",
                    rep["ambiguous"], src["label"], rep["formula_like"])
    op.report = rep


def _rows_text(rows: list[dict[str, Any]], total: int, n: int = 10) -> str:
    got = "、".join(f"{r['row']} 行目 {r['key']}" for r in rows[:n])
    return got + (f" ほか {total - n} 行" if total > n else "")


def describe(op: dict[str, Any]) -> str:
    rep = getattr(op, "report", None)
    if not rep:
        return "ほかの表と突き合わせる"
    what = []
    if rep["take"]:
        what.append(f"「{'」「'.join(rep['take'])}」を入れる")
    if rep["mark"]:
        what.append(f"相手に無い行に「{rep['mark']}」と書く")
    notes = [f"一致 {rep['matched']} 行", f"相手に無い {rep['unmatched']} 行"]
    if rep["unmatched"]:
        notes[-1] += f": {_rows_text(rep['unmatched_rows'], rep['unmatched'])}"
    if rep["ambiguous"]:
        notes.append(f"相手に同じ鍵が違う値で複数あるので空のまま {rep['ambiguous']} 行: "
                     f"{_rows_text(rep['ambiguous_rows'], rep['ambiguous'])}")
    if rep["kept"]:
        notes.append(f"前からある違う値は残した {rep['kept']} セル")
    if rep["no_key"]:
        notes.append(f"突き合わせる列が空の {rep['no_key']} 行は触っていない")
    if rep["formula_like"]:
        notes.append(f"= で始まる文字は写していない {rep['formula_like']} セル")
    return (f"{rep['from']} と「{'・'.join(rep['keys'])}」で突き合わせて{'・'.join(what)}（{'・'.join(notes)}）")
