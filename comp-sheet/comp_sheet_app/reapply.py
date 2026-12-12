"""残した処理を別のブックに当てるときの列の対応を決める部品（読むだけ・書かない）。

見出しで旧列→新列を作る。一意に決まらないものは ambiguous、見つからないものは missing に
分けて返す（聞くのは呼び手＝専門家の仕事）。
"""
from __future__ import annotations

import copy
import logging
import re
import unicodedata

from openpyxl.utils import get_column_letter

from . import xlsx_read

_log = logging.getLogger(__name__)

_MAX_SHEETS = 30
_MIN_PARTIAL = 2  # 部分一致に使う均した見出しの最小の長さ


def _norm(s) -> str:
    """空白・全角半角・大小・記号を均す。"""
    t = unicodedata.normalize("NFKC", str(s or "")).casefold()
    return "".join(ch for ch in t if unicodedata.category(ch)[0] in "LNM")


def _col(x) -> str:
    return str(x or "").strip().upper()


def _match_one(old_header: str, new_cols: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """('one'|'many'|'none', 候補の列) を返す。完全 → 均した → 部分の順。"""
    h = str(old_header or "").strip()
    if not h:
        return "none", []
    stages = [
        [c for c, t in new_cols if str(t).strip() == h],
        [c for c, t in new_cols if _norm(t) and _norm(t) == _norm(h)],
    ]
    nh = _norm(h)
    if len(nh) >= _MIN_PARTIAL:
        stages.append([c for c, t in new_cols
                       if len(_norm(t)) >= _MIN_PARTIAL and (nh in _norm(t) or _norm(t) in nh)])
    for cands in stages:
        if len(cands) == 1:
            return "one", cands
        if len(cands) > 1:
            return "many", cands
    return "none", []


def _new_cols(path, sheet: str, header_row: int | None):
    t = xlsx_read.read_table(path, sheet, header_row=header_row, max_rows=0)
    return t.header_row, [(c.letter, c.header) for c in t.columns if c.header.strip()], len(t.columns)


def _hits(old_headers: dict[str, str], cols) -> int:
    return sum(1 for h in old_headers.values() if _match_one(h, cols)[0] == "one")


def _best_header(path, sheet: str, old_headers, want_row):
    rows = [None]
    if isinstance(want_row, int) and want_row > 0:
        rows.append(want_row)
    best = None
    for hr in rows:
        try:
            r, cols, width = _new_cols(path, sheet, hr)
        except Exception as e:  # noqa: BLE001
            _log.warning("reapply: シート %r の見出しを読めない（行 %r）: %r", sheet, hr, e)
            continue
        score = _hits(old_headers, cols)
        if best is None or score > best[0]:
            best = (score, r, cols, width)
    return best


# ---- 指示・絞り込み・引き方の列の文字の書き換え ----

_LIST = r"[A-Z]{1,3}(?:\s*[〜~～\-:：,、・]\s*[A-Z]{1,3})*"
_RE_COLS = re.compile(r"(?<![A-Za-z])(" + _LIST + r")(\s*列)(?![A-Za-z])")
_RE_LETTER = re.compile(r"[A-Z]{1,3}")
_RE_COLKEY = re.compile(r"col|列|key|by|range", re.I)


def _rewrite_text(text: str, mapping: dict[str, str]) -> str:
    def lst(m):
        body = _RE_LETTER.sub(lambda x: mapping.get(x.group(0), x.group(0)), m.group(1))
        return body + m.group(2)
    return _RE_COLS.sub(lst, text)


def _rewrite_colvalue(v, mapping):
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(_LIST, s):
            return _RE_LETTER.sub(lambda x: mapping.get(x.group(0), x.group(0)), v)
        return _rewrite_text(v, mapping)
    if isinstance(v, list):
        return [_rewrite_colvalue(x, mapping) for x in v]
    return _rewrite(v, mapping)


def _rewrite(obj, mapping):
    if isinstance(obj, str):
        return _rewrite_text(obj, mapping)
    if isinstance(obj, list):
        return [_rewrite(x, mapping) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            nk = mapping.get(_col(k), k) if isinstance(k, str) and _col(k) in mapping else k
            if isinstance(k, str) and _RE_COLKEY.search(k):
                out[nk] = _rewrite_colvalue(v, mapping)
            else:
                out[nk] = _rewrite(v, mapping)
        return out
    return obj


def plan_reapply(process: dict, book_path, sheet: str = "") -> dict:
    process = process or {}
    old_headers = {_col(k): str(v or "") for k, v in (process.get("headers") or {}).items()}
    # 足した列（まだブックに書いていない）は、元のブックにも無いので、見出しで新しいブックと照らす
    added = {_col(k): str(v or "") for k, v in (process.get("added_cols") or {}).items() if _col(k)}
    for k, v in added.items():
        old_headers.setdefault(k, v)
    wanted: list[str] = []
    for k in list(old_headers) + [_col(c) for c in (process.get("read_cols") or [])] \
            + [_col(c) for c in (process.get("write_cols") or [])]:
        if k and k not in wanted:
            wanted.append(k)
    want_row = process.get("header_row")

    # --- シートを決める ---
    infos = []
    try:
        infos = xlsx_read.list_sheets(book_path)
    except Exception as e:  # noqa: BLE001
        _log.warning("reapply: ブックのシート一覧を読めない: %r", e)
    names = [i.name for i in infos]
    visible = [i.name for i in infos if not i.hidden] or names

    chosen = ""
    if sheet and sheet in names:
        chosen = sheet
    else:
        if sheet:
            _log.warning("reapply: 指定のシート %r が無い。自動で選ぶ", sheet)
        old_sheet = str(process.get("sheet") or "")
        if old_sheet in names:
            chosen = old_sheet
        else:
            best_n = -1
            for n in visible[:_MAX_SHEETS]:
                b = _best_header(book_path, n, old_headers, want_row)
                score = b[0] if b else -1
                if score > best_n:
                    best_n, chosen = score, n
            if chosen:
                _log.warning("reapply: 同じ名前のシート %r が無い。見出しの一致が最も多い %r を選んだ（%d 件）",
                              old_sheet, chosen, best_n)

    result = {"sheet": chosen, "header_row": 0, "mapping": {}, "missing": [], "ambiguous": [],
              "suggest": {}, "add_cols": {}, "new_headers": {}, "instruction": process.get("instruction", ""),
              "filters": copy.deepcopy(process.get("filters")),
              "lookup": copy.deepcopy(process.get("lookup"))}
    if not chosen:
        result["missing"] = list(wanted)
        return result

    best = _best_header(book_path, chosen, old_headers, want_row)
    if best is None:
        result["missing"] = list(wanted)
        return result
    _, hrow, cols, width = best
    result["header_row"] = hrow
    result["new_headers"] = dict(cols)

    # --- 列の対応 ---
    mapping: dict[str, str] = {}
    for oc in wanted:
        kind, cands = _match_one(old_headers.get(oc, ""), cols)
        if kind == "one":
            mapping[oc] = cands[0]
        elif kind == "many":
            result["ambiguous"].append({"col": oc, "candidates": cands})
        else:
            result["missing"].append(oc)
    result["mapping"] = mapping

    # --- 書く列が無ければ右端の空きを提案 ---
    used = {c for c, _ in cols} | set(mapping.values())
    right = max([width] + [xlsx_read.column_index_from_string(c) for c in used] + [0])
    write_cols = [_col(c) for c in (process.get("write_cols") or [])]
    for oc in write_cols + [c for c in added if c not in write_cols]:
        if oc in result["missing"]:
            right += 1
            result["suggest"][oc] = get_column_letter(right)
            if oc in added:  # 足した列は新しいブックにも足す（見出しごと。ブックへは最初に書くときに書く）
                result["add_cols"][result["suggest"][oc]] = added[oc]
                _log.info("reapply: 足した列 %s（%r）は新しいブックに無い。右端の %s に足す提案", oc, added[oc], result["suggest"][oc])
            else:
                _log.info("reapply: 書く列 %s は新しいブックに無い。右端の %s を提案", oc, result["suggest"][oc])

    # --- 書き換え ---
    # 対応（mapping）と提案先（suggest＝見つからなかった書く列・足した列の移り先）を一度に書き換える
    rw = {**mapping, **result["suggest"]}
    result["instruction"] = _rewrite_text(str(process.get("instruction") or ""), rw)
    result["filters"] = _rewrite(result["filters"], rw)
    result["lookup"] = _rewrite(result["lookup"], rw)
    return result
