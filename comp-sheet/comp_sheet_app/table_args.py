"""会話から渡る columns・rows を「見出し」と「列の数にぴったり合う行」にする（純粋な関数）。

モデルが渡す形は揺れる（`|`・タブ・Markdown の表・`,` の文字列・JSON の文字・配列・{見出し: 値}）。
区切りは **表全体で 1 つ** に決め、全部の行がちょうど列の数になるときだけ採る。決まらない・合わないときは
何行目が合わないかと直し方を言って断る。
"""

from __future__ import annotations

import csv
import json
import logging
import re
from typing import Any

from comp_sdk import ToolRefused

from .table_ops import _letter, _s

_log = logging.getLogger(__name__)

HOW = ('rows は [["値", "値"], …]（1 行 = 見出しと同じ数・同じ順の値の配列）にして呼び直してください。'
       "値の中に , や 、 があるときは必ず配列にします。表はまだ作っていません")

_PIPE = re.compile(r"(?<!\\)[|｜]")
_SEMI = re.compile(r"[;；]")
_SPACED_SLASH = re.compile(r"\s+[/／]\s+")
_SLASH = re.compile(r"[/／]")
_DATE = re.compile(r"\d+[/／]\d+[/／]\d+")
_MD_RULE = re.compile(r"^(?=.*[|｜])(?=.*-)[|｜\s:\-]+$")  # Markdown の表の区切りの行 |---|:--:|
_COMMAS = re.compile(r"[,，、;；]")


def _refuse(why: str) -> None:
    _log.warning("setup rows refused: %s", why)
    raise ToolRefused(f"{why}。{HOW}")


def _tab(line: str) -> list[str]:
    return [c.strip() for c in line.split("\t")]


def _pipe(line: str) -> list[str]:
    return [c.strip().replace("\\|", "|") for c in _PIPE.split(line)]


def _outer_pipe(line: str) -> list[str]:
    return _pipe(line.strip()[1:-1])


def _comma(line: str) -> list[str]:
    d = "，" if "，" in line and "," not in line else ","
    try:
        return [c.strip() for c in next(csv.reader([line], delimiter=d, skipinitialspace=True))]
    except (csv.Error, StopIteration):
        return [line]


def _ten(line: str) -> list[str]:
    return [c.strip() for c in line.split("、")]


def _by(rx: re.Pattern[str]):
    return lambda line: [c.strip() for c in rx.split(line)]


def _fit(lines: list[str], split: Any, n: int) -> list[list[str]] | None:
    out = [split(x) for x in lines]
    return out if all(len(c) == n for c in out) else None


def _wrapped(line: str) -> bool:
    t = line.strip()
    return len(t) > 1 and t[0] in "|｜" and t[-1] in "|｜"


def _pipe_fit(lines: list[str], n: int) -> list[list[str]] | None:
    if all(_wrapped(x) for x in lines):  # Markdown の表の両端の |
        got = _fit(lines, _outer_pipe, n)
        if got:
            return got
    return _fit(lines, _pipe, n)


def _mismatch(lines: list[str], split: Any, label: str, heads: list[str]) -> None:
    n = len(heads)
    bad = [(i, len(split(x)), x) for i, x in enumerate(lines, 1) if len(split(x)) != n]
    i, k, line = bad[0]
    more = f"（合わない行はほかに {len(bad) - 1} 行）" if len(bad) > 1 else ""
    _refuse(f"rows の {i} 行目は{label}で分けると {k} 個で、列は {n} 列（{'・'.join(heads)}）です"
            f"{more}: 「{line[:60]}」")


def _delimit(lines: list[str], heads: list[str]) -> list[list[str]]:
    """文字列の行を、表全体で 1 つの区切りで分ける（タブ → | → , 、 ; → /）。"""
    n = len(heads)
    if any("\t" in x for x in lines):
        got = _fit(lines, _tab, n)
        if got:
            return got
        if all("\t" in x for x in lines):
            _mismatch(lines, _tab, "タブ", heads)
    if any(_PIPE.search(x) for x in lines):
        got = _pipe_fit(lines, n)
        if got:
            return got
        if all(_PIPE.search(x) for x in lines):  # 区切りは | 。数が合わないのに , へ逃げない
            _mismatch(lines, _pipe, " | ", heads)
        got = _fit(lines, _comma, n)  # 一部の行だけの | は値
        if got:
            return got
        _mismatch(lines, _pipe, " | ", heads)
    soft = [(label, got) for label, split in ((" , ", _comma), (" 、 ", _ten), (" ; ", _by(_SEMI)))
            if (got := _fit(lines, split, n))]
    if len(soft) == 1:
        return soft[0][1]
    if soft:
        _refuse(f"rows の区切りを決められません（{'と'.join(x.strip() for x, _ in soft)}のどれで分けても {n} 列になります）: "
                f"「{lines[0][:60]}」")
    got = _fit(lines, _by(_SPACED_SLASH), n)
    if got:
        return got
    if not any(_COMMAS.search(x) or _DATE.search(x) for x in lines):
        got = _fit(lines, _by(_SLASH), n)
        if got:
            return got
    used = max(((_comma, " , ", re.compile(r"[,，]")), (_ten, " 、 ", re.compile("、")), (_by(_SEMI), " ; ", _SEMI)),
               key=lambda c: sum(bool(c[2].search(x)) for x in lines))
    _mismatch(lines, used[0], used[1], heads)
    return []  # 届かない（_mismatch は必ず断る）


def _json_list(text: str, what: str) -> list[Any] | None:
    """JSON の文字で届いた並び。JSON でなければ None。JSON の書きかけは文字の表として読まずに断る。"""
    if not text.startswith(("[", "{")):
        return None
    try:
        got = json.loads(text)
    except ValueError:
        if re.match(r"\{|\[\s*[\[{\"]", text):
            _refuse(f"{what} が JSON の形なのに JSON として読めません: 「{text[:60]}」")
        return None
    if not isinstance(got, list):
        _refuse(f"{what} は並び（配列）で渡してください")
    return got


def _heads(columns: Any) -> tuple[list[str], dict[str, str]]:
    """見出しの並びと、{id: 見出し}。"""
    from_text = False
    if isinstance(columns, str):
        text = columns.strip(" \r\n\u3000")
        got = _json_list(text, "columns")
        if got is None:
            from_text = True
        columns = got if got is not None else text
    elif isinstance(columns, (list, tuple)) and len(columns) == 1 and isinstance(columns[0], str) \
            and re.search(r"[\t|｜,，]", columns[0]):
        columns, from_text = columns[0], True
    if isinstance(columns, str):
        text = columns.strip()
        if _wrapped(text):
            text = text[1:-1]
        for rx in (re.compile("\t"), _PIPE, re.compile(r"[,，]"), re.compile("、"), _SEMI, _SLASH):
            if rx.search(text):
                items: list[Any] = rx.split(text)
                break
        else:
            items = [text]
        while items and not str(items[-1]).strip():
            items.pop()
    else:
        items = list(columns or [])
    ids: dict[str, str] = {}
    heads: list[str] = []
    for c in items:
        if isinstance(c, dict):
            label = next((str(c[k]) for k in ("label", "header", "title", "name", "id") if c.get(k) not in (None, "")), "")
            key = str(c.get("id") or c.get("key") or label)
        else:
            text = _s(c).strip()
            key, label = (text.split(":", 1) if from_text and ":" in text else (text, text))
        label = label.strip()
        ids[str(key).strip()] = label
        heads.append(label)
    if not heads or any(not h for h in heads):
        _refuse("columns に見出しを 1 つ以上（空でなく）渡してください")
    if len(set(heads)) != len(heads):
        _refuse("見出しが重なっています: " + "・".join(sorted({h for h in heads if heads.count(h) > 1})))
    return heads, ids


def _lines(text: str) -> list[str]:
    return [x.strip(" \r\u3000") for x in text.splitlines() if x.strip() and not _MD_RULE.match(x.strip())]


def _one_column(lines: list[str], heads: list[str]) -> list[list[str]]:
    if lines and all(_wrapped(x) and len(_outer_pipe(x)) == 1 for x in lines):
        return [_outer_pipe(x) for x in lines]
    if (len(lines) == 1 and _COMMAS.search(lines[0])) or (lines and all(_PIPE.search(x) or "\t" in x for x in lines)):
        _refuse(f"列は 1 列（{heads[0]}）ですが、行の中に区切りらしい文字があり、1 つの値か複数かを決められません: "
                f"「{lines[0][:60]}」")
    return [[x] for x in lines]


def _value(v: Any, i: int) -> str:
    if isinstance(v, (list, tuple)):
        if any(isinstance(x, (dict, list, tuple)) for x in v):
            _refuse(f"rows の {i} 行目の値が入れ子になっています。1 つのセルの値は文字か数にしてください")
        return ", ".join(_s(x) for x in v)
    if isinstance(v, dict):
        _refuse(f"rows の {i} 行目の値が入れ子になっています。1 つのセルの値は文字か数にしてください")
    return _s(v)


def _listed(rows: list[Any], heads: list[str], ids: dict[str, str]) -> list[Any]:
    n = len(heads)
    letters = {_letter(i + 1): h for i, h in enumerate(heads)}
    out: list[Any] = []
    for i, r in enumerate(rows, 1):
        if isinstance(r, dict):
            got: dict[str, str] = {}
            for k, v in r.items():
                key = ids.get(str(k).strip(), str(k).strip())
                key = key if key in heads else letters.get(key.upper(), "")
                if not key:
                    _refuse(f"rows の {i} 行目のキー「{k}」は見出し（{'・'.join(heads)}）にありません")
                got[key] = _value(v, i)
            if not got:
                _refuse(f"rows の {i} 行目が空です")
            out.append(got)
        elif isinstance(r, (list, tuple)):
            if len(r) != n:
                _refuse(f"rows の {i} 行目は値が {len(r)} 個で、列は {n} 列（{'・'.join(heads)}）です。"
                        f"空のセルは \"\" を入れます: 「{str(list(r))[:60]}」")
            cells = [_value(v, i) for v in r]
            if n >= 3 and any(len(re.findall(r"[|｜\t]", c)) >= n - 1 for c in cells):
                _refuse(f"rows の {i} 行目は 1 つの値の中に列の区切り（| かタブ）が残っています。列ごとに分けてください: "
                        f"「{str(list(r))[:60]}」")
            out.append(cells)
        else:
            _refuse(f"rows の {i} 行目は値の並びか {{見出し: 値}} にしてください: 「{str(r)[:60]}」")
    return out


def norm_table_args(columns: Any, rows: Any) -> tuple[list[str], list[Any]]:
    """見出しと行に揃える。行は「見出しと同じ数の値の並び」か {見出し: 値}。揃わなければ ToolRefused。"""
    heads, ids = _heads(columns)
    n = len(heads)
    text_lines: list[str] | None = None
    if isinstance(rows, str):
        text = rows.strip(" \r\n\u3000")
        got = _json_list(text, "rows")
        if got is not None:
            rows = got
        else:
            if "\n" not in text and "\\n" in text:
                _log.info("setup rows: the line breaks arrived as a literal backslash-n; reading them as line breaks")
                text = text.replace("\\r", "").replace("\\n", "\n").replace("\\t", "\t")
            text_lines = _lines(text)
    if text_lines is None:
        if rows is None:
            return heads, []
        if not isinstance(rows, list):
            _refuse("rows は行の並び（[[値, …], …] か [{見出し: 値}, …]）で渡してください")
        texts = [isinstance(r, str) for r in rows]
        if rows and all(texts):
            if n == 1:
                return heads, [[r.strip()] for r in rows if r.strip()]
            text_lines = [x.strip(" \r\n\u3000") for x in rows if x.strip() and not _MD_RULE.match(x.strip())]
        elif any(texts):
            _refuse("rows に文字列の行と配列の行が混ざっています")
    if text_lines is None:
        out = _listed(rows, heads, ids)
    elif not text_lines:
        out = []
    elif n == 1:
        out = _one_column(text_lines, heads)
    else:
        out = _delimit(text_lines, heads)
        if n >= 3:
            _listed(out, heads, ids)  # 区切りを取り違えた形（値の中に列の区切りが残る）はここで断る
    if n >= 2 and out and isinstance(out[0], list) and out[0] in (heads, list(ids)):
        out = out[1:]  # 見出しの行が rows にも入っている
    return heads, out
