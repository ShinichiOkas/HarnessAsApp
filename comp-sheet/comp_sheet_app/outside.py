"""アプリの外で書き換えられたブックの取り込み（自由制作レーン）。

AI がスクリプトで xlsx を作り直す・人が Excel で直して保存する、を盤と窓に反映する。見張りの輪は持たない:
- 表を読む（`app._read_table`）たびに、読む前のファイルの更新時刻と大きさを控える（`Sheet.book_seen`）。
- 窓の定期の問い合わせ・`comp_sheet_table` の status が `check` を呼び、控えと違えば読み直して `table_rev` を進める。
  窓は `table_rev` が変わると表を描き直す。
- AI は書き終えたら `sync_book`（action="sync"）を呼ぶ。ほかのブックへの切り替えと、出来の検査もここで行う。

読むだけで、ブックには何も書かない。書き込み待ちと、人が窓で直したセルの印も消さない。窓で直した値が外の変更で
変わっていたら `Sheet.changed_edits` に残し、会話の欄と sync の返りで伝える。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused, no_doc_message

from . import persist, shell_bridge, xlsx_read

log = logging.getLogger(__name__)

ERRORS = {"#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!"}
SHOWN = 10
CLIP = 60


def _signature(book: str) -> tuple[int, int] | None:
    try:
        st = os.stat(book)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _clean(value: Any) -> str:
    return str(value).replace("\r\n", "\n").strip()


def _clip(value: str) -> str:
    return value if len(value) <= CLIP else value[:CLIP] + "…"


def before_read(s: Any) -> tuple[str, tuple[int, int] | None]:
    """読む前の控え。読んでいる間に書き換えられても、次の `changed` で気づける。"""
    book = str(s.state.get("book") or "")
    return book, _signature(book)


def changed(s: Any) -> bool:
    """最後に読んだ後で、アプリの外からブックが書き換えられたか。"""
    book, sig = before_read(s)
    seen = s.book_seen
    return bool(seen and sig and seen[0] == book and seen[1] != sig)


def wrote(s: Any) -> None:
    """アプリが自分で書いた直後に呼ぶ。その書き込みを外の変更に数えない。"""
    s.book_seen = before_read(s)


def after_read(s: Any, seen: tuple[str, tuple[int, int] | None], rows: dict[int, dict[str, str]]) -> bool:
    """読み終えた表を控え、外の変更なら窓に描き直させる（True を返す）。人が窓で直した値との違いも調べる。"""
    moved = bool(s.book_seen and s.book_seen[0] == seen[0] and s.book_seen[1] != seen[1])
    s.book_seen = seen
    if moved:
        s.table_rev += 1
        for key in [k for k, kind in s.result_kind.items() if kind == "written"]:
            s.result_kind.pop(key, None)  # 書いた結果の正はブック
            s.results.pop(key, None)
        refs = getattr(s, "_llm_refs", None) or {}
        s._llm_refs = {k: v for k, v in refs.items() if k[1] != seen[0]}
        log.info("%s was changed outside the app; the table is read again", Path(seen[0]).name)
    before = s.changed_edits
    now: dict[str, dict[str, str]] = {}
    mine = persist.owner(s) == (s.state.get("book"), s.state.get("sheet"))  # 切り替えた前のブックの印とは比べない
    for addr, was in (s.human_values if mine else {}).items():
        if addr not in s.human_cells or addr in s.pending_writes:
            continue
        letters = addr.rstrip("0123456789")
        value = str((rows.get(int(addr[len(letters):])) or {}).get(letters, ""))
        if _clean(value) != _clean(was):
            now[addr] = {"was": was, "now": value}
    s.changed_edits = now
    _tell(s, {a: v for a, v in now.items() if before.get(a) != v})
    return moved


def _tell(s: Any, edits: dict[str, dict[str, str]]) -> None:
    if not edits:
        return
    items = [f"{a}「{_clip(v['was'])}」→「{_clip(v['now'])}」" for a, v in list(edits.items())[:SHOWN]]
    more = f"・ほか {len(edits) - SHOWN} セル" if len(edits) > SHOWN else ""
    shell_bridge.chat(s, "system", "ブックが外で書き換えられ、窓で直したセルの値が変わりました: " + "・".join(items) + more)


def check(s: Any) -> bool:
    """外の変更があれば読み直す。行バッチの途中は待ち、書きかけで読めなければ次の回に任せる。"""
    from . import app as _app

    if s.run.get("running") or not changed(s):
        return False
    try:
        _app._read_table(s)
    except Exception as e:  # noqa: BLE001
        log.info("the changed workbook is not readable yet: %r", e)
        return False
    return True


def issues(book: str, sheet: str, header_row: int) -> list[str]:
    """作り直されたシートの出来を見る（値の誤り・計算されていない式・見出しの抜けと重なり）。"""
    t = xlsx_read.read_table(book, sheet, header_row=header_row, formulas=True)
    out: list[str] = []

    def add(cells: list[str], text: str) -> None:
        if cells:
            out.append(f"{text}: {'・'.join(cells[:SHOWN])}" + (f" ほか {len(cells) - SHOWN} 件" if len(cells) > SHOWN else ""))

    add([f"{c}{r.r}" for r in t.rows for c, v in r.values.items() if v in ERRORS], "エラーの値")
    add(list(t.uncomputed), "計算済みの値が無い式（Excel で開いて保存するまで、盤と窓には空で出る）")
    heads = [c.header.strip() for c in t.columns]
    add([c.letter for c in t.columns
         if not c.header.strip() and any(r.values.get(c.letter, "") != "" for r in t.rows)], "見出しが無い列")
    add(sorted({h for h in heads if h and heads.count(h) > 1}), "重なっている見出し")
    return out


def sync_book(s: Any, path: str, by: str) -> dict[str, Any]:
    """AI が外で作った・書き換えたブックを盤と窓へ反映する（ワーカースレッドで呼ぶ）。`path` が空なら今のブック。"""
    from . import app as _app
    from . import sources

    if s.app.board.snapshot() is None:
        raise ToolRefused(no_doc_message("comp_sheet"))
    s.sync()
    if s.run.get("running"):
        raise ToolRefused("いま行バッチ処理を実行中です。終わるか止めてから sync してください")
    current = str(s.state.get("book") or "")
    target = sources.clean_path(path) or current
    if not target:
        raise ToolRefused("まだブックがありません。作った xlsx のフルパスを path に渡してください")
    if not Path(target).is_absolute():
        raise ToolRefused(f"「{path}」の場所が分かりません。フルパスで渡してください")
    same = bool(current) and os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(current))
    sheet, edits = str(s.state.get("sheet") or ""), dict(s.human_values)
    rev = s.table_rev
    opened = _app._open_book_impl(s, current if same else target, by=by)
    st = s.state
    gone = same and st["sheet"] != sheet
    if gone:  # 開いていたシートが外で消えた・名前が変わった
        s.results.clear()
        s.result_kind.clear()
        s.human_cells.clear()
    _app._read_table(s)
    if (gone or not same) and s.table_rev == rev:
        s.table_rev += 1
    out: dict[str, Any] = {
        "ok": True,
        "book": st["book"],
        "sheet": st["sheet"],
        "sheets": [x["name"] for x in opened["sheets"]],
        "changed": s.table_rev != rev,
        "issues": issues(st["book"], st["sheet"], int(st["header_row"])),
        "human_edits_changed": s.changed_edits,
    }
    if gone and edits:
        out["human_edits_changed"] = {a: {"was": v, "now": ""} for a, v in edits.items()}
        out["note"] = f"開いていたシート「{sheet}」がありません。そのシートで人が直したセルの値を human_edits_changed に出します"
        _tell(s, out["human_edits_changed"])
    elif s.changed_edits:
        out["note"] = ("人が窓で直したセルの値が、外の書き換えで変わっています。あなたの書き換えが原因なら "
                       "action=\"edit\" の set_cells で was の値に戻してください")
    s.human_values.update({a: v["now"] for a, v in s.changed_edits.items()})  # 伝えたので、次からは今の値と比べる
    s.changed_edits = {}
    s.save(by=by)
    log.info("synced %s/%s (changed=%s, %d issue(s))", Path(st["book"]).name, st["sheet"], out["changed"], len(out["issues"]))
    return out


def chat_line(got: dict[str, Any]) -> str:
    line = f"{Path(got['book']).name} の「{got['sheet']}」を" + ("読み込みました" if got["changed"] else "確かめました（前から変わっていません）")
    return line + ("。気になる所: " + "／".join(got["issues"]) if got["issues"] else "")
