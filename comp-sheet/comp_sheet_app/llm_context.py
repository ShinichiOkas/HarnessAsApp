"""AI（MCP ホスト）に渡す表の手がかりと資料の本文。

`board.render_for_llm(doc, focus, stats=, refs=)` は純関数のまま。ここは ⑴ 読んだ表（`s.table`）から列ごとの値の入り方を数え
（`profile`・表が替わるまで控える）⑵ 資料（盤の `refs`: ファイルのパス・同じブックの `sheet:名`）の本文を控える（`refresh_refs`。
ファイル・ブックを読むのでループの外で呼ぶ）。描くとき（ループの上）は控えだけを読み、読めていない資料は題と「まだ読めていない」を出す。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from . import board as B
from . import derived_ops, outside, sources

REF_FILE_MAX = 200_000  # バイト。これより大きいファイルは本文を控えない

_lock = threading.Lock()


def profile(table: dict[str, Any] | None, header_row: int) -> dict[str, Any]:
    """データの行（見出しの行より下）で、列ごとに値が入っている行の割合。"""
    rows = [r for r in ((table or {}).get("rows") or []) if int(r.get("r", 0)) > int(header_row or 0)]
    n = len(rows)
    counts: dict[str, int] = {}
    for r in rows:
        for c, v in (r.get("c") or {}).items():
            if str(v).strip():
                counts[c] = counts.get(c, 0) + 1
    return {"rows": n, "max_col": int((table or {}).get("max_col") or 0),
            "fill": {c: (k / n if n else 0.0) for c, k in counts.items()}}


def stats_for(s: Any, doc: Any) -> dict[str, Any] | None:
    """盤の文書が今読んでいる表（同じブック・シート）なら、その値の入り方（控えつき）。違えば None（見出しだけ描く）。"""
    t = getattr(s, "table", None)
    p = B.process_of(doc)
    st = getattr(s, "state", {}) or {}
    if t is None or not p["book"] or (p["book"], p["sheet"]) != (st.get("book"), st.get("sheet")):
        return None
    key = (id(t), int(st.get("header_row") or 0), len(t.get("rows") or []))
    cached = getattr(s, "_llm_profile", None)
    if cached and cached[0] == key:
        return cached[1]
    got = profile(t, int(st.get("header_row") or 0))
    s._llm_profile = (key, got)
    return got


def _read_one(s: Any, ref: str, book: str) -> str:
    from . import shell_bridge

    if ref.startswith("sheet:"):
        return shell_bridge.sheet_reference(book, ref[len("sheet:"):])
    p = Path(ref)
    if p.stat().st_size > REF_FILE_MAX:
        raise ValueError(f"大きすぎます（{p.stat().st_size} バイト・上限 {REF_FILE_MAX}）")
    return p.read_text(encoding="utf-8-sig")  # 切るのは描くとき（board._refs_lines が「以下省略」を出す）


def refresh_refs(s: Any, refs: list[str] | None = None, book: str | None = None) -> None:
    """資料の本文を控える（ループの外で呼ぶ）。読めない物はログに残して控えに「読めません」を入れる。"""
    st = getattr(s, "state", {}) or {}
    refs = list(refs if refs is not None else st.get("refs") or [])
    book = book if book is not None else str(st.get("book") or "")
    cache: dict[tuple[str, str], str] = getattr(s, "_llm_refs", None) or {}
    for ref in refs:
        key = (ref, book if ref.startswith("sheet:") else "")
        if key in cache:
            continue
        try:
            body = _read_one(s, ref, book)
        except Exception as e:  # noqa: BLE001
            s.app.logger.warning("expert context: 資料を読めません（専門家には題だけ見せます） %s: %s", ref, e)
            body = f"（読めません: {type(e).__name__}: {e}）"
        cache[key] = body
    with _lock:
        s._llm_refs = cache


def refs_for(s: Any, doc: Any) -> list[tuple[str, str]]:
    """盤の refs を (名前, 本文) で。控えに無い物は「まだ読めていない」（ループの上でファイルを読まない）。"""
    p = B.process_of(doc)
    cache = getattr(s, "_llm_refs", None) or {}
    out: list[tuple[str, str]] = []
    missing = 0
    for ref in p["refs"]:
        key = (ref, p["book"] if ref.startswith("sheet:") else "")
        name = f"シート {ref[len('sheet:'):]}" if ref.startswith("sheet:") else Path(ref).name
        if key in cache:
            out.append((name, cache[key]))
        else:
            missing += 1
            out.append((name, "（本文はまだ読めていません。次のターンで見えます）"))
    total = sum(len(b) for _, b in out)
    if total > B.REF_BUDGET:
        s.app.logger.warning("expert context: degraded: 資料の本文が %d 字あり、専門家には先頭の %d 字だけ見せます", total, B.REF_BUDGET)
    if missing:
        s.app.logger.warning("expert context: degraded: %d 件の資料の本文が控えに無く、題だけ見せます", missing)
    return out


VALUES_BUDGET = 8000  # 専門家に見せる表の中身（TSV）の上限（字）


def values_lines(s: Any, doc: Any, budget: int = VALUES_BUDGET) -> list[str]:
    """表の中身（見出しの行から、TSV で上限まで）。表を作り直す・並べ替える・まとめる頼みに専門家が値を使えるように。"""
    if stats_for(s, doc) is None:
        return []
    t = s.table or {}
    hr = int(s.state.get("header_row") or 0)
    n = int(t.get("max_col") or 0)
    if not n:
        return []
    letters = [B.col_letter(i) for i in range(1, n + 1)]
    rows = [r for r in t.get("rows") or [] if r["r"] >= hr and any(v != "" for v in r["c"].values())]
    out = [f"## 表の中身（{s.state.get('sheet')}・見出しの行から・TSV・列は A〜{letters[-1]}）"]
    used = 0
    for i, r in enumerate(rows):
        line = f"{r['r']}\t" + "\t".join(" ".join(str(r["c"].get(c, "")).split()) for c in letters)
        if used + len(line) > budget:
            out.append(f"（以下 {len(rows) - i} 行は上限 {budget} 字を越えたので省きました）")
            s.app.logger.info("expert context: table values cut at %d of %d rows", i, len(rows))
            break
        used += len(line)
        out.append(line)
    return out


def _sheets_key(book: str) -> tuple[str, int] | None:
    try:
        return (book, Path(book).stat().st_mtime_ns)
    except OSError:
        return None


def refresh_sheets(s: Any, book: str | None = None) -> None:
    """今のブックのシートの一覧と見出しを控える（ファイルを読むのでループの外で呼ぶ。変わっていなければ読まない）。"""
    book = book if book is not None else str((getattr(s, "state", {}) or {}).get("book") or "")
    key = _sheets_key(book) if book else None
    if key is None or (getattr(s, "_llm_sheets", None) or {}).get("key") == key:
        return
    try:
        items = sources.overview(book)
    except Exception as e:  # noqa: BLE001
        s.app.logger.warning("expert context: degraded: ほかのシートを専門家に見せられません %s: %s", book, e)
        items = []
    s._llm_sheets = {"key": key, "items": items}


def sheet_lines(s: Any, doc: Any) -> list[str]:
    """今のシートのほかのシート（名前・行の数・見出し）。控えだけを読む。"""
    p = B.process_of(doc)
    cached = getattr(s, "_llm_sheets", None) or {}
    if not p["book"] or (cached.get("key") or ("",))[0] != p["book"]:
        return []
    others = [x for x in cached.get("items") or [] if x["name"] != p["sheet"]]
    if not others:
        return []
    out = [
        "## このブックのほかのシート（中身は道具 comp_sheet_table の action=\"read\"・sheet で読める。"
        "別のブックはフルパスを path で指す。突き合わせは comp_sheet_table の action=\"edit\"・op lookup、"
        "行ごとの一括処理は comp_sheet_batch を使用する）"
    ]
    for x in others:
        out.append(f"- {x['name']}{'（非表示）' if x['hidden'] else ''}: {x['rows']} 行・見出し "
                   f"{'・'.join(x['headers']) or '（読めない・無し）'}"[:600])
    return out


def render(s: Any):
    """`app.whiteboard(render_for_llm=…)` に渡す関数（s は後から決まってよい）。"""
    def fn(doc: Any, focus: str) -> str:
        try:
            stats = stats_for(s(), doc)
            refs = refs_for(s(), doc)
        except Exception:  # noqa: BLE001 — 手がかりが作れなくても盤は描く
            sh = s()
            if sh is not None:
                sh.app.logger.exception("expert context: degraded: 表の手がかり・資料を付けられません")
            stats, refs = None, None
        text = B.render_for_llm(doc, focus, stats=stats, refs=refs)
        try:
            vals = values_lines(s(), doc) if stats is not None else []
        except Exception:  # noqa: BLE001
            s().app.logger.exception("expert context: degraded: 表の中身を付けられません")
            vals = []
        try:
            others = sheet_lines(s(), doc) if s() is not None else []
        except Exception:  # noqa: BLE001
            s().app.logger.exception("expert context: degraded: ほかのシートの一覧を付けられません")
            others = []
        try:
            made = derived_ops.board_lines(s()) if s() is not None else []
        except Exception:  # noqa: BLE001
            s().app.logger.exception("expert context: degraded: 足したシートの op を付けられません")
            made = []
        tail = others + vals + made
        if s() is not None and outside.changed(s()):
            tail.insert(0, "⚠ ブックが外で書き換えられています。下の表は前の中身です。comp_sheet_table の action=\"sync\" で読み直してください")
        return text + ("\n" + "\n".join(tail) if tail else "")
    return fn


def schedule_refresh(s: Any) -> None:
    """盤が替わったとき（ループの上）: 資料の控えに無い物があれば、ループの外で読む。"""
    st = getattr(s, "state", {}) or {}
    refs = list(st.get("refs") or [])
    book = str(st.get("book") or "")
    cache = getattr(s, "_llm_refs", None) or {}
    key = _sheets_key(book) if book else None
    stale = key is not None and (getattr(s, "_llm_sheets", None) or {}).get("key") != key
    if not stale and not any((r, book if r.startswith("sheet:") else "") not in cache for r in refs):
        return
    import asyncio

    def work() -> None:
        refresh_sheets(s, book)
        refresh_refs(s, refs, book)

    loop = getattr(s, "loop", None)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is None:  # ループの外（スレッド）なら、その場で読む
        work()
        return
    if loop is not running:
        s.app.logger.warning("expert context: degraded: 知らないループの上で呼ばれたので資料を読みません")
        return
    t = loop.create_task(asyncio.to_thread(work))
    s._bg.add(t)
    t.add_done_callback(s._bg.discard)
