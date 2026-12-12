"""人が開いたブックの元シートの守り: 直接書き換える前の門と、「元は変えていない」と言ってよいかの確かめ。

- この道具が書けるのは開いているシートだけで、op には別のシートを行き先にする形が無い。専門家の呼び出しは、元のシートの
  セルを直接書き換えるときに `sheet`（開いているシートの名前）を言わなければ、1 セルも書かない（足したシートを直す
  つもりの op が元のシートに当たらないように）。
- 直接書き換えた所は住み家の控え（`source_edits.json`）に残し、書き換える前の部品の指紋と比べる。「変えていない」と
  言うのは、この回の前後で元のシートの部品がバイト単位で同じ・控えに書き換えが無い（または部品が書き換える前と
  バイト単位で同じに戻った）・書き込み待ちが無い、の全部を確かめたときだけ。確かめられなければ言わない。
- 行の処理（流して列に書き戻す道）の書き込みはここの控えに入らない。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from . import xlsx_add_sheet

log = logging.getLogger("comp_sheet.source_guard")

_RECORD = "source_edits.json"  # ブックのパス → {シート名: {"pristine": 指紋, "cells": {番地: 前の値}, "copy": 控えの名前}}
_SHOWN = 10
_VALUE = 30  # 返事に出す前の値 1 つの字数（返りの上限を越えない）


def _clip(value: Any) -> str:
    text = str(value)
    return text if len(text) <= _VALUE else text[:_VALUE] + "…"


def _key(book: Path) -> str:
    return os.path.normcase(os.path.abspath(book))


def _read(s: Any) -> dict[str, Any] | None:
    """控え。無ければ空。読めなければ None（「変えていない」とは言わない側に倒す）。"""
    try:
        got = json.loads((Path(s.app.data_dir) / _RECORD).read_text(encoding="utf-8"))
        if not isinstance(got, dict) or not all(isinstance(v, dict) for v in got.values()):
            raise ValueError("unexpected shape")
        return got
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("source guard: %s not readable; the source sheet is not verified: %r", _RECORD, e)
        return None


def _write(s: Any, record: dict[str, Any]) -> bool:
    target = Path(s.app.data_dir) / _RECORD
    tmp = target.with_name(_RECORD + ".tmp")
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)
        return True
    except OSError as e:
        log.warning("source guard: %s not written: %r", _RECORD, e)
        return False


def wrong_target(open_sheet: str, target: str) -> str:
    return (f"何も書いていません。この道具が扱えるのは開いているシート「{open_sheet}」だけで、シート「{target}」は"
            "直せません（足したシートは直せません。直すには、そのシートを作ったときの op と今回の op を全部まとめて、"
            "開いているシートに当て直し、同じ to_sheet を付けて呼んでください）")


def refusal(open_sheet: str, writes: dict[str, str], applied: list[dict[str, Any]], target: str | None,
            added_sheets: list[str]) -> str:
    """元のシートを直接書き換える回を断る理由（書いてよければ ""）。`target` は呼び手が言った書き換え先で、
    None は言わせない呼び手（AI の受け口・試験）。"""
    if not writes:
        return ""
    stray = [str(o.get("to_sheet")).strip() for o in applied
             if o.get("op") != "aggregate" and str(o.get("to_sheet") or "").strip() not in ("", open_sheet)]
    if not stray and (target is None or target == open_sheet):
        return ""
    cells = "・".join(list(writes)[:_SHOWN]) + ("ほか" if len(writes) > _SHOWN else "")
    log.warning("source guard: in-place write refused on %s (%d cell(s); declared sheet %r; other destination %r)",
                open_sheet, len(writes), target, stray[:3])
    other = "・".join(dict.fromkeys(stray))
    head = (f"何も書いていません。この束は、開いている元のシート「{open_sheet}」のセル（{cells}）を直接書き換えます"
            + (f"（to_sheet の「{other}」には書けません）" if other else "") + "。")
    keep = (f"元のシートを書き換えるのが利用者の依頼なら、to_sheet を付けずに sheet=\"{open_sheet}\" を付けて"
            "呼び直してください。")
    made = f"（この道具が足したシート: {'・'.join(added_sheets)}）" if added_sheets else ""
    return (head + keep + f"足したシートを直すつもりなら{made}、そのシートを作ったときの並べ替え・削除・集計の op と"
            "今回の op を全部まとめて、同じ to_sheet を付けて呼んでください（元のシートに当て直して作り直します。"
            "並べ替え・削除・集計を含まない束は元のシートに当たります）。作り直せない形なら、できないと利用者に伝えてください")


def remember(s: Any, book: Path, sheet: str, pristine: str, before: dict[str, str], copy_name: str) -> bool:
    """直接書き換える前に控える（控えられなければ False。呼び手は書かない）。"""
    record = _read(s)
    if record is None:
        return False
    entry = record.setdefault(_key(book), {}).get(sheet)
    if entry is None:
        entry = record[_key(book)][sheet] = {"pristine": pristine, "cells": {}, "copy": copy_name}
    for addr, old in before.items():
        entry["cells"].setdefault(addr, old)
    return _write(s, record)


def claim(s: Any, book: Path, sheet: str, digest_before: str) -> tuple[bool, str]:
    """元のシートを「変えていない」と言ってよいか。返りは (よい, よくないときに必ず伝える文)。
    `digest_before` はこの回が何か書く前の `sheet_digest`。"""
    now = xlsx_add_sheet.sheet_digest(book, sheet)
    record = _read(s)
    if not digest_before or not now or record is None:
        log.warning("source guard: %s!%s not verified; no unchanged statement", book.name, sheet)
        return False, f"元のシート「{sheet}」が元のままかは確かめられません"
    entry = (record.get(_key(book)) or {}).get(sheet)
    waiting = len(s.pending_writes)
    if entry and not waiting and entry.get("pristine") == now:  # 控えから戻した等で、部品がバイト単位で元どおり
        del record[_key(book)][sheet]
        _write(s, record)
        entry = None
    if entry:
        got = list((entry.get("cells") or {}).items())
        cells = "・".join(f"{a} は前は「{_clip(v)}」" if v else f"{a} は前は空" for a, v in got[:_SHOWN])
        if len(got) > _SHOWN:
            cells += f"・ほか {len(got) - _SHOWN} セル"
        copy_name = str(entry.get("copy") or "")
        kept = (f"。書き換える前の版は住み家の generations/{copy_name}" if copy_name
                and (Path(s.app.data_dir) / "generations" / copy_name).is_file() else "。書き換える前の版は残っていません")
        if waiting:
            return False, (f"元のシート「{sheet}」への書き込みが待っていて（{waiting} セル。Excel を閉じると書き換わる）、"
                           f"元のままとは言えません（{cells}）{kept}")
        return False, f"この道具は元のシート「{sheet}」を直接書き換えた（{cells}）ので、元のままではありません{kept}"
    if waiting:
        return False, f"書き込み待ちが {waiting} セルあるので、元のシート「{sheet}」が元のままとは言えません"
    if now != digest_before:
        log.warning("source guard: %s!%s changed during this call without a record", book.name, sheet)
        return False, f"元のシート「{sheet}」の中身がこの回の間に変わっています"
    return True, ""
