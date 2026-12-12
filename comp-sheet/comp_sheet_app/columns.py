"""表の右端に新しい列を足して書き先にする（列の追加）。

足した列は、ブックに書くまで `Sheet.state["added_cols"]`（{列の文字: 見出し}。盤の欄でもある＝開き直し・別の PC で戻る）に在る（`added_for` ＝ [ブック, シート] の
ときだけ有効。ブック・シートが替われば捨てる）。表を読むとき `overlay` が見出しの行に混ぜて空の列として返し、ブックへ書く
とき `header_cells` が見出しのセルも一緒に書く。書けたら `written` が状態から外し、以後はふつうの列として読まれる。
"""

from __future__ import annotations

from typing import Any

from comp_sdk import ToolRefused

from .xlsx_write import _col_name, _col_num

MAX_COL = 702  # 列の文字は 3 字まで（盤の検めと同じ）ただし ZZ（702）までを使う


def _book_key(s: Any) -> list[str]:
    return [str(s.state.get("book") or ""), str(s.state.get("sheet") or "")]


def active(s: Any) -> dict[str, str]:
    """今のブック・シートの足した列（{列: 見出し}）。別のブック・シートの物なら捨てて空。"""
    st = s.state
    added = st.get("added_cols") or {}
    if added and st.get("added_for") != _book_key(s):
        s.app.logger.info("added columns dropped (book/sheet changed): %s", ",".join(added))
        st["added_cols"], st["added_for"] = {}, _book_key(s)
        s.save()  # 盤の足した列も外す（残すと別のブックへ付いて回る）
        return {}
    return added


def _header_row_cells(s: Any) -> dict[str, str]:
    t = s.table or {}
    hr = int(s.state.get("header_row") or 0)
    return next((r["c"] for r in t.get("rows", []) if r["r"] == hr), {})


def overlay(s: Any, out: dict[str, Any]) -> dict[str, Any]:
    """読んだ表（`_read_table` の出力）に足した列を混ぜる。ブックに同じ列の見出しが既にあれば足した列から外す。"""
    added = dict(active(s))
    if not added:
        return out
    hr = int(s.state.get("header_row") or 0)
    head = next((r for r in out["rows"] if r["r"] == hr), None)
    if head is None:
        return out
    for col in list(added):
        if head["c"].get(col, "") != "":  # もうブックにある（Excel で書いた・前に書けた）
            s.app.logger.info("added column %s is now in the book (header %r); treated as a normal column", col, head["c"][col])
            added.pop(col)
            continue
        head["c"][col] = added[col]
        out["max_col"] = max(int(out.get("max_col") or 0), _col_num(col))
    if added != s.state.get("added_cols"):
        s.state["added_cols"] = added
        s.save()  # ブックにあった列は盤の足した列からも外す
    return out


def added_headers(s: Any) -> dict[str, str]:
    return dict(active(s))


def header_cells(s: Any, book: str, sheet: str, batch: dict[str, str]) -> dict[str, str]:
    """書き込みの束（{"CT3": …}）に足した列のセルがあれば、その列の見出しのセル（{"CT2": "判定"}）を返す。"""
    if (book, sheet) != (s.state.get("book"), s.state.get("sheet")):
        return {}
    added = active(s)
    if not added:
        return {}
    hr = int(s.state.get("header_row") or 0)
    if hr <= 0:
        return {}
    cols = {"".join(ch for ch in a if ch.isalpha()) for a in batch}
    return {f"{c}{hr}": added[c] for c in cols if c in added}


def written(s: Any, header_addrs: dict[str, str]) -> None:
    """見出しをブックへ書けたので、足した列を状態から外す（以後はふつうの列）。"""
    added = s.state.get("added_cols") or {}
    changed = False
    for addr in header_addrs:
        col = "".join(ch for ch in addr if ch.isalpha())
        if added.pop(col, None) is not None:
            changed = True
            s.app.logger.info("added column %s written to the book (header %r)", col, header_addrs[addr])
    if changed:
        s.save()  # 書けた列は盤からも外す（以後はふつうの列）


def _ensure_table(s: Any) -> dict[str, Any]:
    from . import app as _app
    s.sync()
    if s.state.get("book") and not s.state.get("sheet"):
        raise ToolRefused("シートを選んでください")
    return _app._read_table(s)  # ブックが無い（新規の処理）なら見出しの行だけの表


def _occupied(t: dict[str, Any]) -> set[int]:
    """どこかの行（見出しの行を含む）にセルがある列（番号）。"""
    return {_col_num(letter) for r in t.get("rows", []) for letter, v in r["c"].items() if v != ""}


def _find_col(heads: dict[str, str], key: str) -> str:
    """after に渡された見出し（または列の文字）を列の文字にする。"""
    k = str(key).strip()
    for letter, h in heads.items():
        if str(h).strip() == k:
            return letter
    letter = k.upper().removesuffix("列")
    if letter.isalpha() and len(letter) <= 3 and letter in heads:
        return letter
    raise ToolRefused(f"「{key}」という見出しの列がありません（見出し: {'・'.join(str(h) for h in heads.values())}）")


def add_column(s: Any, header: str, after: str = "") -> dict[str, Any]:
    """見出し `header` の列を足す。`after`（見出しか列の文字）があればその右、無ければ見出しの行の最後の使われている列の右。"""
    header = str(header or "").strip()
    if not header:
        raise ToolRefused("列の見出しを書いてください")
    t = _ensure_table(s)
    heads = {k: v for k, v in _header_row_cells(s).items() if str(v).strip() != ""}
    for letter, h in heads.items():
        if str(h).strip() == header:
            raise ToolRefused(f"見出し「{header}」の列は既にあります（{letter} 列）")
    used = _occupied(t)
    start = _col_num(_find_col(heads, after)) if str(after or "").strip() else max((_col_num(k) for k in heads), default=0)
    n = start + 1
    while n in used:
        n += 1
    if n > MAX_COL:
        raise ToolRefused("これ以上右に列を足せません（ZZ 列まで）")
    col = _col_name(n)
    active(s)  # 別のブック・シートの物を捨てる
    s.state["added_cols"] = {**(s.state.get("added_cols") or {}), col: header}
    s.state["added_for"] = _book_key(s)
    s.save()
    s.emit("saved")
    s.app.logger.info("added column %s (%r) after %s", col, header, _col_name(start) if start else "-")
    return _result(s, col, header)


def _result(s: Any, col: str, header: str) -> dict[str, Any]:
    from . import app as _app
    t = _app._read_table(s)
    return {"ok": True, "col": col, "header": header, "table": t, "headers": _app._headers(s),
            "added_cols": dict(s.state.get("added_cols") or {})}


def remove_column(s: Any, col: str) -> dict[str, Any]:
    """足した列（まだブックに書いていない物）を外す。ブックにある列は外せない。"""
    letter = str(col or "").strip().upper().removesuffix("列")
    s.sync()
    added = active(s)
    if letter not in added:
        raise ToolRefused(f"{letter or '（空）'} 列は足した列ではありません（ブックにある列は外せません）")
    if s.run.get("running"):
        raise ToolRefused("いま流しています。止めてから外してください")
    if any("".join(ch for ch in a if ch.isalpha()) == letter for a in s.pending_writes):
        raise ToolRefused(f"{letter} 列に書き込み待ちがあります。書いてから（または Excel を閉じてから）にしてください")
    header = added.pop(letter)
    s.state["added_cols"] = added
    for key in ("read_cols", "write_cols"):
        s.state[key] = [c for c in s.state.get(key) or [] if c != letter]
    for res in s.results.values():
        res.pop(letter, None)
    s.save()
    s.emit("saved")
    s.app.logger.info("removed added column %s (%r)", letter, header)
    from . import app as _app
    t = _app._read_table(s)
    return {"ok": True, "removed": letter, "header": header, "table": t, "headers": _app._headers(s),
            "added_cols": dict(added)}


def ensure_columns(s: Any, headers: Any) -> dict[str, str]:
    """見出しの並びを列にする。ブック（足した列を含む）に同じ見出しがあればその列、無ければ右端に足す。{見出し: 列の文字}。"""
    out: dict[str, str] = {}
    for h in headers or []:
        h = str(h or "").strip()
        if not h or h in out:
            continue
        _ensure_table(s)
        heads = _header_row_cells(s)
        found = next((k for k, v in heads.items() if str(v).strip() == h), None)
        out[h] = found if found else add_column(s, h)["col"]
    return out


def register(app: Any, s: Any) -> None:
    """人の道具 `comp_sheet_add_column`・`comp_sheet_remove_column` を足す（MCP には出ない）。"""

    @app.human_tool
    def comp_sheet_add_column(caller: str, header: str, after: str = "") -> dict:
        """表の右端（after の見出し・列の文字があればその右）に、見出し header の空の列を足す。書き先にできる。
        ブックには、その列へ最初に書くときに見出しごと書く。返りは新しい列の文字と今の表（見出しつき）。"""
        return add_column(s, header, after)

    @app.human_tool
    def comp_sheet_remove_column(caller: str, col: str) -> dict:
        """足した列（まだブックに書いていない物）を外す。ブックにある列は外せない。"""
        return remove_column(s, col)
