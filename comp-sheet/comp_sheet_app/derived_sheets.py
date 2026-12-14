"""人が開いたブックで「結果を新しいシートに出す」段取り（書くのは `xlsx_add_sheet`・op を当てるのは `table_ops`）。

元のシートは並びを変えない。並びを変える依頼は、回の ops を全部、元の表の写しに当てて、結果を同じブックの
新しいシートにする。返りと会話の文は、実際に足せたシートだけから作る。
"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any

from . import derived_ops, new_book, outside, row_notes, source_guard, table_ops, xlsx_add_sheet, xlsx_read
from .xlsx_write import BookLocked, is_locked

log = logging.getLogger(__name__)

RESULT_NOTE = "結果は値の一覧で、式や書式は付かない。非表示の行や列も出る"
NOTICE = "元は変えていない。" + RESULT_NOTE  # 前半は source_guard.claim で確かめたときだけ言う
_ORDER = ("sort", "move_rows", "move_column")
_REBUILD = ("delete_rows", "delete_column", "dedupe")


_RECORD = "own_sheets.json"  # この道具が足したシートの控え: ブックのパス → {シート名: 足した直後の部品の指紋}


def _record_key(book: Path) -> str:
    return os.path.normcase(os.path.abspath(book))


def _read_record(s: Any) -> dict[str, dict[str, str]]:
    try:
        got = json.loads((Path(s.app.data_dir) / _RECORD).read_text(encoding="utf-8"))
        if not isinstance(got, dict) or not all(isinstance(v, dict) for v in got.values()):
            raise ValueError("unexpected shape")
        return got
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("derived sheets: %s not readable; no earlier sheet will be rebuilt: %r", _RECORD, e)
        return {}


def replaceable(s: Any, book: Path, source_sheet: str) -> dict[str, str]:
    """同じ名前で作り直してよいシート: この道具がこのブックに足して、その後 XML の部品が 1 バイトも変わっていない物
    （読んでいる元のシートは除く）。Excel などで保存し直されると指紋が変わるので、作り直さない側に倒れる。"""
    mine = _read_record(s).get(_record_key(book)) or {}
    return {n: d for n, d in mine.items() if n != source_sheet and d and xlsx_add_sheet.part_digest(book, n) == d}


def _remember(s: Any, book: Path, names: list[str]) -> None:
    record = _read_record(s)
    mine = record.setdefault(_record_key(book), {})
    for n in names:
        mine[n] = xlsx_add_sheet.part_digest(book, n)
    target = Path(s.app.data_dir) / _RECORD
    tmp = target.with_name(_RECORD + ".tmp")
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)
    except OSError as e:
        log.warning("derived sheets: %s not written; %s will not be rebuilt later: %r", _RECORD, ", ".join(names), e)


def tag_source(table: dict[str, Any]) -> dict[str, Any]:
    """列と行に元の位置の印を付ける（並べ替えた後も、値の型と日付の表示形式を元のセルから写せる）。"""
    t = copy.deepcopy(table)
    for c in t.get("columns") or []:
        c["src"] = c["letter"]
    for row in t.get("rows") or []:
        row["src"] = row["r"]
    return t


def settle(before: dict[str, Any], ops: list[dict[str, Any]],
           fails: list[dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    """新しいシートに回すか。並びを変える op が、写しに当てれば 1 つでも通るときだけ回す。
    どれも通らない回はいつもの道（値は元のシートへ書く）で、断る理由は写しに当てて分かった本当の理由にする。"""
    blocked = [f["op"] for f in fails if f.get("layout")]
    if not blocked:
        return False, fails
    _, again = table_ops.apply(dict(before, keep_layout=False), ops)
    why = {id(f["op"]): f["reason"] for f in again}
    if any(id(op) not in why for op in blocked):
        return True, fails
    log.warning("derived sheets: the reordering op(s) fail on a copy too (%s); no new sheet, the rest stays on the "
                "source sheet", "; ".join(why[id(op)] for op in blocked))
    return False, [{"op": f["op"], "reason": why[id(f["op"])]} if f.get("layout") else f for f in fails]


def op_reasons(fails: list[dict[str, Any]]) -> list[str]:
    return [f"{f['op'].get('op') if isinstance(f['op'], dict) else f['op']}: {f['reason']}" for f in fails]


def locked_reason(book: Path, names: list[str]) -> str:
    return (f"シート「{'」「'.join(names)}」は足していません: {book.name} が Excel で開かれています。"
            "Excel で閉じてから、同じ依頼をもう一度言ってください（シートを足すのは書き込み待ちにできません）")


def add(s: Any, book: Path, tables: list[dict[str, Any]], source_sheet: str) -> tuple[list[str], str]:
    """シートを足す（書く前の版を世代に残す・全部か無し）。返りは (足した名前, 足せなかった理由)。
    前に足して変わっていないシートと同じ名前なら作り直し、その表に `replaced` の印を付ける。"""
    names = [str(t.get("sheet") or "") for t in tables]
    if not tables:
        return [], ""
    if is_locked(book):
        log.warning("derived sheets: %s is open elsewhere; sheet(s) not added: %s", book.name, ", ".join(names))
        return [], locked_reason(book, names)
    gen = new_book.keep_generation(s, book)
    try:
        with s.write_lock:
            own = replaceable(s, book, source_sheet)
            added = xlsx_add_sheet.add_sheets(book, tables, source_sheet=source_sheet, replace=own)
            _remember(s, book, added)
    except BookLocked as e:
        log.warning("derived sheets: %s; sheet(s) not added: %s", e, ", ".join(names))
        return [], locked_reason(book, names)
    except xlsx_add_sheet.SheetRefused as e:
        log.warning("derived sheets: refused: %s", e)
        return [], str(e)
    for t in tables:
        if t.get("sheet") in own:
            t["replaced"] = True
    if gen is not None:
        log.info("derived sheets: previous %s kept as %s", book.name, gen.name)
    return added, ""


def extra_for_op(op: dict[str, Any]) -> str:
    return str(op.get("to_sheet") or "").strip() if op.get("op") == "aggregate" else ""


def left_out_note(tables: list[dict[str, Any]]) -> str:
    """集計に入らなかった数でない値の知らせ（足せた表の分だけ）。"""
    got = [f"{head}: {n} 個" for t in tables for head, n in (t.get("left_out") or {}).items()]
    return f"数でないセルは計算に入れていない（{'・'.join(got)}）" if got else ""


def replaced_note(tables: list[dict[str, Any]]) -> str:
    got = [str(t["sheet"]) for t in tables if t.get("replaced")]
    return f"シート「{'」「'.join(got)}」は前にこの道具が足したままだったので、同じ名前で作り直した" if got else ""


def add_aggregates(s: Any, book: Path, extra: list[dict[str, Any]], applied: list[dict[str, Any]],
                   source_sheet: str) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """集計のシートを足す。使えない名前の物だけを落とす。返りは (足した名前, 残った applied, 理由)。"""
    have = xlsx_add_sheet.sheet_names(book)
    own = replaceable(s, book, source_sheet)
    good: list[dict[str, Any]] = []
    reasons: list[str] = []
    bad: set[str] = set()
    for t in extra:
        why = xlsx_add_sheet.name_problem(t["sheet"], have, own)
        if not why and good:
            why = xlsx_add_sheet.name_problem(t["sheet"], [g["sheet"] for g in good])
        if why:
            bad.add(t["sheet"])
            reasons.append(f"aggregate: {why}")
        else:
            good.append(t)
    added, why = add(s, book, good, source_sheet)
    if why:
        bad.update(g["sheet"] for g in good)
        reasons.append(f"aggregate: {why}")
    return added, [o for o in applied if not (o.get("op") == "aggregate" and extra_for_op(o) in bad)], reasons


def _uncomputed(book: Path, sheet: str, header_row: int) -> int:
    try:
        return len(xlsx_read.read_table(book, sheet, header_row=header_row, formulas=True).uncomputed)
    except Exception as e:  # noqa: BLE001 — 注意書きが作れないだけ
        log.warning("derived sheets: uncomputed formulas of %s!%s not counted: %r", book.name, sheet, e)
        return 0


def into_new_sheet(s: Any, book: Path, before: dict[str, Any], ops: list[dict[str, Any]], why: str) -> dict[str, Any]:
    """並びを変える op を含む回: ops を全部、元の表の写しに当てて新しいシートにする。元のシートは変えない。"""
    source = str(before["sheet"])
    after, fails = table_ops.apply(dict(tag_source(before), keep_layout=False), ops)
    applied = [o for o in ops if not any(f["op"] is o for f in fails)]
    reasons = op_reasons(fails)
    extra = list(after.pop("extra_sheets", None) or [])
    on_main = [o for o in applied if o.get("op") != "aggregate"]

    def refused(more: list[str]) -> dict[str, Any]:
        log.info("derived sheets (%s): nothing added to %s (%s)", why, book.name, "; ".join(reasons + more))
        return {"ok": False, "applied": "", "refused": reasons + more, "book": str(book), "sheet": source}

    if not applied:
        return refused([])
    have = xlsx_add_sheet.sheet_names(book)
    tables = list(extra)
    main = None
    if on_main:
        name = next((str(o["to_sheet"]).strip() for o in on_main if str(o.get("to_sheet") or "").strip()), "")
        if not name:
            used = {o.get("op") for o in on_main}
            suffix = "_並べ替え" if used & set(_ORDER) and not used & set(_REBUILD) else "_作り直し"
            name = xlsx_add_sheet.free_name(source, have + [t["sheet"] for t in extra], suffix)
        main = after
        main["sheet"] = name
        main["header_row"] = 1  # 新しいシートは見出しが 1 行目。行は詰めて振り直す（回の中で入れた式の参照も）
        table_ops._remap(main, renumber=True)
        tables = [main] + extra
    problems = []
    own = replaceable(s, book, source)
    taken: list[str] = []
    for t in tables:
        p = xlsx_add_sheet.name_problem(t["sheet"], have, own)
        if not p and taken:
            p = xlsx_add_sheet.name_problem(t["sheet"], taken)
        if p:
            problems.append(p)
        taken.append(t["sheet"])
    if problems:
        return refused(problems)
    digest = xlsx_add_sheet.sheet_digest(book, source)
    added, problem = add(s, book, tables, source)
    if problem:
        return refused([problem])
    outside.wrote(s)
    s.table_rev = getattr(s, "table_rev", 0) + 1
    s.emit("saved")
    shown = main if main is not None else extra[0]
    unchanged, changed = source_guard.claim(s, book, source, digest)
    notes = [NOTICE] if unchanged else [changed, RESULT_NOTE]
    if on_main:
        notes.append(f"この回の操作は全部、新しいシート「{shown['sheet']}」の側にだけ当てた")
    if any(o.get("formula") for o in applied):
        notes.append("この回で入れた式だけは式のまま")
    notes += [n for n in (replaced_note(tables), left_out_note(extra)) if n]
    n = _uncomputed(book, source, int(before.get("header_row") or 1))
    if n:
        notes.append(f"元のシートの、計算されていない式のセル {n} 個は空で出る（Excel で開いて保存すると値が入る）")
    said = row_notes.notes(after, len(before.get("rows") or []))
    recorded = derived_ops.note_added(s, book, source, added, applied)
    notes += list(said.values()) + [x for x in (recorded.get("order_note"),) if x]
    log.info("derived sheets (%s): %s: %s -> %s; %d op(s) applied, %d refused", why, book.name, source,
             ", ".join(added), len(applied), len(fails))
    return {"ok": True, "applied": table_ops.describe(applied), "refused": reasons, "book": str(book), "sheet": source,
            "new_book": False, **({"source_unchanged": True} if unchanged else {"source_changed": changed}),
            "result_sheet": shown["sheet"],
            "rows": len(shown.get("rows") or []), "columns": [c["header"] for c in shown.get("columns") or []],
            "extra_sheets": added, **said, **recorded, "note": "。".join(notes)}


def chat_line(got: dict[str, Any]) -> str:
    names = "」「".join(got["extra_sheets"])
    changes = got["applied"].replace("\n", "／")
    head = f"元のシート「{got['sheet']}」は触らず、" if got.get("source_unchanged") else ""
    line = (f"{head}{Path(got['book']).name} の新しいシート「{names}」に出しました"
            f"（「{got['result_sheet']}」は {got['rows']} 行 × {got.get('n_columns') or len(got['columns'])} 列）: "
            f"{changes}。{got['note']}")
    if got.get("refused"):
        line += "。当てられなかった op: " + "／".join(got["refused"])
    return line
