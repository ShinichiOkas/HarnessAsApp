"""comp-sheet の盤の型（`app.whiteboard(...)` に渡すフック）。

盤の文書は「処理」1 つ: ブック・シート・見出しの行・絞り込み・
指示・読む列／書く列・資料（ファイルのパス・同じブックのシート `sheet:名`）・試す行数・並列・引き方。
住み家に版つきで残り、次に開けば同じ処理を流せる。**表の中身と結果は盤に入れない**（大きい・ブックが正。結果と
書き込み待ちは `persist.py` の `data_dir/results.json`）。

op は 1 種だけ: `{"action": "set", "key": <欄>, "value": <値>}`。欄ごとに検め、合わない op は `OpFailure` で返す
（残りは当たる）。鍵（`touches`）は欄の名前（`instruction` を人と AI が同時に直したら衝突として断る）。
フックはどれも純関数（入力を書き換えない）。
"""

from __future__ import annotations

import copy
import re
from typing import Any

from comp_sdk._types import REPLACE_ACTION, WILDCARD_KEY, OpFailure

FORMAT_NAME = "comp-sheet/1"
SUFFIX = ".json"
SCRATCHPAD = "processes"
SET = "set"

Doc = dict[str, Any]
Op = dict[str, Any]

FILTER_OPS = ("startswith", "contains", "equals", "nonempty", "empty")
INSTRUCTION_MAX = 20000
_COL = re.compile(r"^[A-Z]{1,3}$")

#: 欄と既定（ここが処理の欄の唯一の正。app.py の DEFAULT_STATE もここから作る）
FIELDS: dict[str, Any] = {
    "book": "", "sheet": "", "header_row": 0,
    "filters": [], "instruction": "", "read_cols": [], "write_cols": [],
    "refs": [], "trial_n": 10, "parallel": 4, "lookup": {}, "on_filled": "skip", "headers": {},
    # 足した列（columns.py）: {列の文字: 見出し}（ブックに書くまで）と、足した先の [ブック, シート]。開き直し・別の PC でも残す
    "added_cols": {}, "added_for": [],
}

#: 書く列に既に値がある行をどうするか。skip＝飛ばす（既定）／overwrite＝上書きする／ask＝聞く（流す前に件数を出して止める）
ON_FILLED = ("skip", "overwrite", "ask")

LABELS = {
    "book": "ブック", "sheet": "シート", "header_row": "見出しの行", "filters": "絞り込み", "instruction": "指示",
    "read_cols": "読む列", "write_cols": "書く列", "refs": "資料", "trial_n": "試す行数", "parallel": "並列",
    "lookup": "引き方", "on_filled": "値がある行", "headers": "見出し",
    "added_cols": "足した列", "added_for": "足した列の先",
}


def empty() -> Doc:
    doc: Doc = {"format": FORMAT_NAME, "metadata": {"title": "処理"}}
    doc.update(copy.deepcopy(FIELDS))
    return doc


def sniff(doc: Any) -> bool:
    return isinstance(doc, dict) and doc.get("format") == FORMAT_NAME


def process_of(doc: Any) -> dict[str, Any]:
    """盤の文書から処理の欄だけを写す（無い欄・形の崩れた欄は既定）。"""
    out = copy.deepcopy(FIELDS)
    if not isinstance(doc, dict):
        return out
    for k in FIELDS:
        if k in doc and _check(k, doc[k]) is None:
            out[k] = copy.deepcopy(doc[k])
    return out


# ---------------------------------------------------------------- 欄ごとの検め（None なら合う・文字列なら断る理由）
def _cols_ok(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(c, str) and _COL.match(c) for c in v) and len(set(v)) == len(v)


def _check(key: str, v: Any) -> str | None:
    if key in ("book", "sheet"):
        return None if isinstance(v, str) else f"{LABELS[key]}は文字列です"
    if key == "instruction":
        if not isinstance(v, str):
            return "指示は文字列です"
        return None if len(v) <= INSTRUCTION_MAX else f"指示が長すぎます（{INSTRUCTION_MAX} 字まで）"
    if key == "header_row":
        return None if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else "見出しの行は 0 以上の整数です（0 は推す）"
    if key == "trial_n":
        return None if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 1000 else "試す行数は 1〜1000 の整数です"
    if key == "parallel":
        return None if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 16 else "並列は 1〜16 の整数です"
    if key in ("read_cols", "write_cols"):
        return None if _cols_ok(v) else f"{LABELS[key]}は列の文字（A・G・AB）の重ならない並びです"
    if key == "refs":
        return None if isinstance(v, list) and all(isinstance(r, str) and r.strip() for r in v) else "資料はパスか「sheet:名」の並びです"
    if key == "filters":
        if not isinstance(v, list):
            return "絞り込みは {col, op, value} の並びです"
        for f in v:
            if not (isinstance(f, dict) and isinstance(f.get("col"), str) and _COL.match(f["col"])
                    and f.get("op") in FILTER_OPS and isinstance(f.get("value", ""), str)):
                return f"絞り込みの形が読めません（col は列の文字・op は {'・'.join(FILTER_OPS)}・value は文字列）"
        return None
    if key == "lookup":
        return None if isinstance(v, dict) else "引き方は {tool, args, outputs} の形です"
    if key == "headers":
        return None if isinstance(v, dict) and all(isinstance(k, str) and _COL.match(k) and isinstance(x, str) for k, x in v.items()) \
            else "見出しは {列の文字: 見出しの文字} の形です"
    if key == "added_cols":
        return None if isinstance(v, dict) and all(isinstance(k, str) and _COL.match(k) and isinstance(x, str) and x.strip()
                                                  for k, x in v.items()) else "足した列は {列の文字: 見出しの文字} の形です"
    if key == "added_for":
        return None if isinstance(v, list) and (not v or (len(v) == 2 and all(isinstance(x, str) for x in v))) \
            else "足した列の先は [ブック, シート] か空です"
    if key == "on_filled":
        return None if v in ON_FILLED else f"値がある行の扱いは {'・'.join(ON_FILLED)} のどれかです"
    return f"知らない欄です: {key}（{'・'.join(FIELDS)}）"


def apply(doc: Doc, ops: list[Op]) -> tuple[Doc, list[Op], list[OpFailure]]:
    new = copy.deepcopy(doc)
    applied: list[Op] = []
    failures: list[OpFailure] = []
    for op in ops:
        if not isinstance(op, dict) or op.get("action") != SET:
            failures.append(OpFailure(op, f"op は {{\"action\": \"set\", \"key\", \"value\"}} だけです（{op.get('action') if isinstance(op, dict) else op!r}）"))
            continue
        key, value = op.get("key"), op.get("value")
        why = _check(key, value) if isinstance(key, str) else "key がありません"
        if why is not None:
            failures.append(OpFailure(op, why))
            continue
        # 読む列と書く列は重ならない（片方を入れたら、もう片方から外すのは呼び手の op で。ここでは断る）
        if key in ("read_cols", "write_cols"):
            other = new.get("write_cols" if key == "read_cols" else "read_cols") or []
            both = [c for c in value if c in other]
            if both:
                failures.append(OpFailure(op, f"{'・'.join(both)} 列が読む列と書く列の両方に入ります（先にもう片方から外してください）"))
                continue
        new[key] = copy.deepcopy(value)
        applied.append(copy.deepcopy(op))
    return new, applied, failures


def touches(doc: Doc, op: Op) -> frozenset[str]:
    if isinstance(op, dict) and op.get("action") == SET and op.get("key") in FIELDS:
        k = op["key"]
        # 読む列・書く列は互いの重なりを検めるので一緒に守る
        return frozenset({"read_cols", "write_cols"}) if k in ("read_cols", "write_cols") else frozenset({k})
    return frozenset({WILDCARD_KEY})


def diff(old: Doc, new: Doc) -> list[Op]:
    """外の書き換えを op に（変わった欄ごとの set）。書く列を先に外す順にする（重なりで断られないように）。"""
    a, b = process_of(old), process_of(new)
    ops = [{"action": SET, "key": k, "value": b[k]} for k in FIELDS if a[k] != b[k]]
    # 列は「減らす方」を先に当てる（読む列⇄書く列の入れ替えが 1 束で通るように）
    def rank(op: Op) -> int:
        if op["key"] in ("read_cols", "write_cols"):
            return 0 if len(op["value"]) < len(a[op["key"]]) else 1
        return 2
    return sorted(ops, key=rank)


def restore(doc: Doc, prev: Doc, keys: set[str]) -> list[Op]:
    ops = diff(doc, prev)
    if WILDCARD_KEY in keys:
        return ops
    return [op for op in ops if op["key"] in keys or ({"read_cols", "write_cols"} & keys and op["key"] in ("read_cols", "write_cols"))]


def describe(ops: list[Op]) -> str:
    parts: list[str] = []
    for op in ops or []:
        if not isinstance(op, dict):
            continue
        if op.get("action") == REPLACE_ACTION:
            parts.append("文書を置き換えた")
            continue
        k = op.get("key")
        v = op.get("value")
        label = LABELS.get(k, str(k))
        if k == "book" and isinstance(v, str):
            parts.append(f"ブック {v.replace(chr(92), '/').rsplit('/', 1)[-1] or '—'}")
        elif k in ("sheet",) and isinstance(v, str):
            parts.append(f"シート「{v}」")
        elif k in ("read_cols", "write_cols") and isinstance(v, list):
            parts.append(f"{label} {','.join(v) or '—'}")
        elif k == "filters" and isinstance(v, list):
            parts.append(f"絞り込み {len(v)} 件")
        elif k == "instruction":
            parts.append("指示を直した")
        elif k == "refs" and isinstance(v, list):
            parts.append(f"資料 {len(v)} 件")
        elif k == "added_cols" and isinstance(v, dict):
            parts.append(f"足した列 {','.join(sorted(v, key=col_index)) or '—'}")
        elif k in ("header_row", "trial_n", "parallel", "on_filled"):
            parts.append(f"{label} {v}")
        else:
            parts.append(label)
    return "・".join(dict.fromkeys(parts)) or "変更なし"


#: 専門家に見せる資料の本文の上限（字・全部の資料の合計）と、見出し 1 つの長さの上限
REF_BUDGET = 12000
HEADER_MAX = 40


def col_letter(i: int) -> str:
    """1 → A・27 → AA。"""
    out = ""
    while i > 0:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def col_index(letter: str) -> int:
    n = 0
    for ch in letter:
        n = n * 26 + (ord(ch) - 64)
    return n


def _columns_lines(headers: dict[str, str], stats: dict[str, Any] | None) -> list[str]:
    """見出しの全部（60 列で切らない）と、表の値の入り方（stats があるとき）。"""
    def short(h: str) -> str:
        h = " ".join(str(h).split())
        return h if len(h) <= HEADER_MAX else h[:HEADER_MAX] + "…"

    fill = (stats or {}).get("fill") or {}
    has = stats is not None
    cols = sorted(headers, key=col_index)
    def tag(c: str) -> str:
        return f"[値 {round(100 * float(fill.get(c, 0)))}%]" if has else ""
    items = [f"{c}={short(headers[c])}{tag(c)}" for c in cols]
    out = ["## 列（見出しの行の全部" + ("・[値 n%]＝データの行のうち値が入っている割合" if has else "") + "）"]
    for i in range(0, len(items), 8):
        out.append("・".join(items[i:i + 8]))
    if not has:
        return out
    empty = [f"{c}={short(headers[c])}" for c in cols if not fill.get(c)]
    if empty:
        out.append("- 値が入っていない列（書く列の候補）: " + "・".join(empty))
    nohead = [c for c, v in sorted(fill.items(), key=lambda kv: col_index(kv[0])) if v and c not in headers]
    if nohead:
        out.append("- 見出しが無いが値がある列: " + "・".join(f"{c}[値 {round(100 * float(fill[c]))}%]" for c in nohead[:20]))
    last = max([col_index(c) for c in headers] + [col_index(c) for c, v in fill.items() if v] + [int(stats.get("max_col") or 0)])
    free = [col_letter(last + k) for k in (1, 2)]
    out.append(f"- 表の右端は {col_letter(last) if last else '—'} 列。次の空き列（見出しが無くても書く列にできる・理由などの書き先）: "
               + "・".join(free))
    out.append(f"- データの行: {int(stats.get('rows') or 0)} 行")
    return out


def _refs_lines(refs: list[tuple[str, str]] | None) -> list[str]:
    if not refs:
        return []
    out = ["## 資料の本文（refs。カテゴリ名などはこの表記に合わせる）"]
    left = REF_BUDGET
    for name, body in refs:
        if left <= 0:
            out.append(f"### {name}\n（上限 {REF_BUDGET} 字を越えたので省きました）")
            continue
        text = str(body or "")
        cut = text[:left]
        left -= len(cut)
        out.append(f"### {name}\n{cut}" + ("\n（以下省略）" if len(cut) < len(text) else ""))
    return out


def render_for_llm(doc: Doc, focus: str, *, stats: dict[str, Any] | None = None,
                   refs: list[tuple[str, str]] | None = None) -> str:
    """盤を専門家の文脈に。stats（表の値の入り方）と refs（資料の本文）はアプリが渡す（無ければ見出しだけ）。"""
    p = process_of(doc)
    flt = "・".join(f"{f['col']}列 {f['op']} {f.get('value', '')}".rstrip() for f in p["filters"]) or "なし"
    lk = p["lookup"] or {}
    lines = [
        "# 処理（comp-sheet の盤）",
        f"- book: {p['book'] or '（未選択）'}",
        f"- sheet: {p['sheet'] or '（未選択）'}",
        f"- header_row: {p['header_row'] or '推す'}",
        f"- filters: {flt}",
        f"- read_cols: {','.join(p['read_cols']) or 'なし'}",
        f"- write_cols: {','.join(p['write_cols']) or 'なし'}",
        f"- refs: {'・'.join(p['refs']) or 'なし'}",
        f"- trial_n: {p['trial_n']}／parallel: {p['parallel']}／on_filled: {p['on_filled']}",
    ]
    if lk:
        lines.append(f"- lookup: {lk.get('tool', '')} {lk.get('outputs', {})}")
    lines.append("## instruction")
    lines.append(p["instruction"] or "（空）")
    if p["added_cols"]:
        lines.append("- 足した列（まだブックに書いていない・書き先にできる）: "
                     + "・".join(f"{c}={h}" for c, h in sorted(p["added_cols"].items(), key=lambda kv: col_index(kv[0]))))
    if p["headers"] or stats:
        lines += _columns_lines(p["headers"], stats)
    lines += _refs_lines(refs)
    return "\n".join(lines)


OPS_DOC = """盤は「処理」1 つ。返してよい op は set だけ（欄ごと）:
{"action": "set", "key": "instruction", "value": "B列とD列を参考に、G列に分類、H列に理由を書く"}
{"action": "set", "key": "read_cols", "value": ["B", "D"]}
{"action": "set", "key": "write_cols", "value": ["G", "H"]}
{"action": "set", "key": "filters", "value": [{"col": "A", "op": "startswith", "value": "2026_"}]}
欄: book（ブックの絶対パス）・sheet・header_row（0＝推す）・filters（op は startswith|contains|equals|nonempty|empty）・
instruction・read_cols・write_cols（列の文字。読む列と書く列は重ねない）・refs（資料のパスか "sheet:名"）・
trial_n（1〜1000）・parallel（1〜16）・lookup・headers（列の見出し。表を読んだアプリが入れる・直さない）・added_cols（足した列。アプリが入れる・直さない）・on_filled（書く列に値がある行: skip|overwrite|ask）。
読む列⇄書く列を入れ替えるときは、先に外す側の op を並べる。"""
