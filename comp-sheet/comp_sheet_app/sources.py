"""今の表のほかの表を読む（同じブックの別シート・パスで渡した別のブック）。読むだけで、どのブックも書き換えない。

- 別のブックは、道具の引数で渡されたフルパスをそのまま読む。表の中の文字をパスとして読むことはない
- `overview`: ブックのシートの一覧と見出し（専門家の入力に載せる）
- `read_view`: 専門家の道具 `comp_sheet_table(action="read")` の返り（TSV を上限まで・続きは start_row）
- `attach`: op `lookup` に相手の表を読んで付ける（`table_lookup` はファイルに触れない）

どれもファイルを読むので、イベントループの外で呼ぶ。理由の文は人にそのまま見せる（道具の名前を書かない）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from . import table_lookup, xlsx_read

log = logging.getLogger(__name__)

SHEETS_MAX = 20  # 専門家の入力に載せるシートの数
HEADS_MAX = 40  # 1 シートで載せる見出しの数
VIEW_BUDGET = 3300  # read_view の返りの上限（字。専門家の道具の返りの上限より小さく）
BOOK_SUFFIXES = (".xlsx", ".xlsm")


class SourceError(Exception):
    """相手の表を読めない理由（人に見せる文）。"""


def clean_path(path: str) -> str:
    """貼られたパスの前後の空白・引用符・かぎ括弧を外す。"""
    return str(path or "").strip().strip("\"'「」`").strip()


def _locate(book: str, path: str) -> tuple[Path, str]:
    """(読む場所, 人に見せるファイル名)。path が空なら今のブック。どちらでも開くのは読むためだけ。"""
    if not path:
        if not book:
            raise SourceError("ブックがまだ開かれていません")
        return Path(book), Path(book).name
    p = Path(path)
    if not p.is_absolute():
        raise SourceError(f"「{path}」の場所が分かりません。ドライブ名から始まるフルパスで指してください")
    if p.suffix.lower() not in BOOK_SUFFIXES:
        raise SourceError(f"{p.name} は読めません。読めるのは xlsx と xlsm です。Excel で xlsx として保存した物を指してください")
    if not p.is_file():
        raise SourceError(f"ファイルが見つかりません: {p}（フォルダ名とファイル名を確かめてください）")
    return p, p.name


def _sheets(p: Path, name: str) -> list[Any]:
    try:
        return xlsx_read.list_sheets(p)
    except FileNotFoundError:
        raise SourceError(f"ファイルが見つかりません: {p}") from None
    except Exception as e:  # noqa: BLE001
        log.warning("sources: cannot read %s: %r", p, e)
        raise SourceError(f"{name} は読めません（壊れている・パスワードつき・xlsx の中身でない可能性があります）。"
                          "Excel で開き直して xlsx で保存した物を指してください") from None


def _pick(book_name: str, infos: list[Any], sheet: str) -> str:
    names = [i.name for i in infos]
    want = sheet.strip()
    if want:
        hit = next((n for n in names if n == want), None) or next(
            (n for n in names if n.strip().casefold() == want.casefold()), None)
        if hit:
            return hit
        raise SourceError(f"{book_name} にシート「{want}」はありません（あるのは {'・'.join(names)}）")
    visible = [i.name for i in infos if not i.hidden] or names
    if len(visible) == 1:
        return visible[0]
    raise SourceError(f"{book_name} にはシートが複数あります。どれかを指してください（{'・'.join(names)}）")


def _table(p: Path, book_name: str, sheet: str, header_row: Any = None) -> Any:
    try:
        hr = int(header_row or 0) or xlsx_read.guess_header_row(p, sheet)
        return xlsx_read.read_table(p, sheet, header_row=hr)
    except Exception as e:  # noqa: BLE001
        log.warning("sources: cannot read sheet %s of %s: %r", sheet, p, e)
        raise SourceError(f"{book_name} のシート「{sheet}」は読めません（{type(e).__name__}）") from None


def load(book: str, path: str = "", sheet: str = "", header_row: Any = None,
         current: tuple[str, int] = ("", 0)) -> tuple[str, list[str], Any]:
    """(ブックのファイル名, シート名の一覧, 読んだ表)。今のシートは今の見出しの行で読む。"""
    path = clean_path(path)
    p, book_name = _locate(book, path)
    infos = _sheets(p, book_name)
    name = _pick(book_name, infos, sheet)
    if not path and not header_row and name == current[0]:
        header_row = current[1]
    return book_name, [i.name for i in infos], _table(p, book_name, name, header_row)


def attach(s: Any, ops: list[Any], book: str, current: tuple[str, int] = ("", 0)) -> list[Any]:
    """op `lookup` に相手の表を付けた写しを返す。呼び手が書いた `_` の欄は捨てる（値を持ち込ませない）。"""
    out: list[Any] = []
    for op in ops:
        if not (isinstance(op, dict) and op.get("op") == "lookup"):
            out.append(op)
            continue
        got = table_lookup.LookupOp({k: v for k, v in op.items() if not str(k).startswith("_")})
        try:
            path, sheet = str(got.get("path") or ""), str(got.get("sheet") or "")
            if not path and not sheet.strip():
                raise SourceError("相手の表を sheet（同じブックのシート名）か path（別のブックのフルパス）で指してください")
            book_name, _names, t = load(book, path, sheet, got.get("header_row"), current)
            label = f"{book_name} の「{t.sheet}」" if clean_path(path) else f"シート「{t.sheet}」"
            got.source = {"label": label, "columns": [{"letter": c.letter, "header": c.header} for c in t.columns],
                          "rows": [r.values for r in t.rows]}
        except SourceError as e:
            log.warning("sources: lookup source not read: %s", e)
            got.source_error = str(e)
        out.append(got)
    return out


def _line(r: int, values: list[Any]) -> str:
    return f"{r}\t" + "\t".join(" ".join(str(v).split()) for v in values)


def read_view(s: Any, path: str = "", sheet: str = "", start_row: int = 0) -> dict[str, Any]:
    """表を 1 枚、読むだけで返す（行番号つきの TSV。上限で切って next_row を返す）。"""
    st = getattr(s, "state", {}) or {}
    cur = (str(st.get("sheet") or ""), int(st.get("header_row") or 0))
    try:
        if not path and not sheet.strip():
            sheet = cur[0]
        book_name, names, t = load(str(st.get("book") or ""), path, sheet, None, cur)
    except SourceError as e:
        log.warning("sources: read refused: %s", e)
        return {"ok": False, "reason": str(e)}
    cols = [c for c in t.columns]
    rows = [r for r in t.rows if any(str(v) != "" for v in r.values.values())]
    out: dict[str, Any] = {"ok": True, "book": book_name, "sheet": t.sheet, "sheets": names, "header_row": t.header_row,
                           "rows": len(rows), "tsv": ""}
    lines = [_line(t.header_row, [c.header for c in cols])]
    used = len(str(out)) + len(repr(lines[0]))
    for r in (r for r in rows if r.r >= int(start_row or 0)):
        line = _line(r.r, [r.values.get(c.letter, "") for c in cols])
        if used + len(repr(line)) > VIEW_BUDGET:
            out["next_row"] = r.r
            break
        used += len(repr(line))
        lines.append(line)
    out["tsv"] = "\n".join(lines)
    if len(str(out)) > VIEW_BUDGET + 150:  # 見出しだけで上限を越える（列が非常に多い）
        log.warning("sources: degraded: the view of %s is cut to the limit", t.sheet)
        out["tsv"] = out["tsv"][: VIEW_BUDGET - 600]
        out["cut"] = True
    return out


def overview(book: str) -> list[dict[str, Any]]:
    """シートごとの名前・行の数（<dimension> から）・見出し。読めないシートは見出しなしで残す。"""
    p = Path(book)
    out: list[dict[str, Any]] = []
    for info in _sheets(p, p.name)[:SHEETS_MAX]:
        item = {"name": info.name, "hidden": info.hidden, "rows": 0, "headers": []}
        try:
            hr = xlsx_read.guess_header_row(p, info.name)
            t = xlsx_read.read_table(p, info.name, header_row=hr, max_rows=0)
            item["rows"] = max(info.max_row - hr, 0)
            item["headers"] = [c.header for c in t.columns if c.header][:HEADS_MAX]
        except Exception as e:  # noqa: BLE001
            log.warning("sources: degraded: headers of sheet %s are not shown to the expert: %r", info.name, e)
        out.append(item)
    return out
