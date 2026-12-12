"""この道具が足したシートを、どの op で作ったかの控え（住み家の `sheet_ops.json`）。

足したシートを直す頼みは、元のシートに op を全部当て直して作り直す。専門家が前の回の op を覚えていないと並びを
推測で組み直し、頼まれていない並べ替えが入る。
そこで op を控えて、道具の返りと盤に出す。前の版に無かった行の並べ替えが入った回は、返りと会話の行で言う
（頼まれた並べ替えかどうかは機械では分からないので、止めない）。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from . import table_ops

log = logging.getLogger("comp_sheet.derived_ops")

_RECORD = "sheet_ops.json"  # ブックのパス → {シート名: {"source": 元のシート, "ops": [...]}}
_ROW_ORDER = ("sort", "move_rows")
_OPS_MAX = 700  # 1 枚ぶんの op の字数の上限
_BOARD_SHEETS = 5  # 盤に出す枚数（新しいほう）
HOW = ("足したシートを直す頼みでは、そのシートを作った op をそのまま先に並べて今回の分だけ足し、元のシートに当てて"
       "同じ to_sheet を付けて呼ぶ。作った op に並べ替えが無ければ、頼まれない限り並べ替えを足さない")


def _key(book: str | Path) -> str:
    return os.path.normcase(os.path.abspath(book))


def _read(s: Any) -> dict[str, Any]:
    try:
        got = json.loads((Path(s.app.data_dir) / _RECORD).read_text(encoding="utf-8"))
        if not isinstance(got, dict) or not all(isinstance(v, dict) for v in got.values()):
            raise ValueError("unexpected shape")
        return got
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("derived ops: degraded: %s not readable; earlier ops are not shown: %r", _RECORD, e)
        return {}


def _text(ops: list[dict[str, Any]]) -> str:
    text = json.dumps(ops, ensure_ascii=False)
    if len(text) <= _OPS_MAX:
        return text
    return text[:_OPS_MAX] + f"…（長いので省いた。全 {len(ops)} op: {'・'.join(str(o.get('op')) for o in ops)}）"


def _order_of(op: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in op.items() if k != "to_sheet"}, ensure_ascii=False, sort_keys=True)


def note_added(s: Any, book: str | Path, source: str, sheets: list[str], ops: list[dict[str, Any]]) -> dict[str, str]:
    """足した（作り直した）シートの op を控える。返りは道具の返りに足す欄（`sheet_ops`・要るときだけ `order_check`
    と、会話の行に出す `order_note`）。"""
    if not sheets or not ops:
        return {}
    record = _read(s)
    mine = record.setdefault(_key(book), {})
    new_order: dict[str, str] = {}  # op の中身 → 人に見せる言い方
    for name in sheets:
        before = mine.pop(name, None)  # 入れ直して、新しい順にする
        if isinstance(before, dict):
            had = {_order_of(o) for o in before.get("ops") or [] if isinstance(o, dict)}
            new_order.update({_order_of(o): table_ops.describe([o]) for o in ops
                              if o.get("op") in _ROW_ORDER and _order_of(o) not in had})
        mine[name] = {"source": source, "ops": ops}
    target = Path(s.app.data_dir) / _RECORD
    tmp = target.with_name(_RECORD + ".tmp")
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)
    except OSError as e:
        log.warning("derived ops: degraded: %s not written: %r", _RECORD, e)
    out = {"sheet_ops": f"「{'」「'.join(sheets)}」を作った op: {_text(ops)}。{HOW}"}
    if new_order:
        said = "／".join(new_order.values())
        log.info("derived ops: a row order not in the previous version of %s was applied", ", ".join(sheets))
        out["order_note"] = f"前の版には無かった並べ替えを当てました: {said}"
        out["order_check"] = (f"前の版には無かった並べ替えを当てた: {said}。利用者が並べ替えを頼んでいないなら、"
                              "その op を外して同じ to_sheet で呼び直す")
    return out


def board_lines(s: Any) -> list[str]:
    """盤に足す、今のブックの「足したシートと作った op」。"""
    book = str((getattr(s, "state", None) or {}).get("book") or "")
    if not book:
        return []
    got = [(name, e) for name, e in (_read(s).get(_key(book)) or {}).items() if isinstance(e, dict)]
    if not got:
        return []
    out = [f"## この道具が足したシートと、作った op（{HOW}）"]
    out += [f"- {name}（元: {e.get('source')}）: {_text(e.get('ops') or [])}" for name, e in got[-_BOARD_SHEETS:]]
    return out
