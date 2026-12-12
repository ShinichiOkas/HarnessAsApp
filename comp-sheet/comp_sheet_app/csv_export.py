"""専門家が表を CSV に書き出す。ブックは読むだけ。

置き場はアプリが決める（処理の住み家。呼び手はパスを渡せない）。同じ名前があれば番号を足して上書きしない。
BOM つき UTF-8・CRLF（Excel でそのまま開ける形。窓の「表を書き出し…」と同じ）。
ファイルを読み書きするので、イベントループの外で呼ぶ。
"""

from __future__ import annotations

import csv
import io
import logging
import re
from pathlib import Path
from typing import Any

from . import new_book, sources, table_ops

log = logging.getLogger("comp_sheet.csv_export")

_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
NAME_MAX = 80


def _write_new(folder: Path, stem: str, data: bytes) -> Path:
    """まだ無い名前に書く（排他で作る。上書きしない）。"""
    folder.mkdir(parents=True, exist_ok=True)
    p, n = folder / f"{stem}.csv", 2
    while True:
        try:
            with open(p, "xb") as f:
                f.write(data)
            return p
        except FileExistsError:
            p, n = folder / f"{stem} ({n}).csv", n + 1


def export(s: Any, sheet: str = "", where: Any = None, columns: Any = None) -> dict[str, Any]:
    """今のブックのシートを CSV にする。`where`（{col, op, value}）で行を、`columns` で列を絞れる。"""
    st = getattr(s, "state", {}) or {}
    cur = (str(st.get("sheet") or ""), int(st.get("header_row") or 0))
    try:
        book_name, _names, t = sources.load(s, str(st.get("book") or ""), "", sheet.strip() or cur[0], None, cur)
        view = {"columns": [{"letter": c.letter, "header": c.header} for c in t.columns],
                "rows": [{"r": r.r, "c": {k: "" if v is None else str(v) for k, v in r.values.items()}}
                         for r in t.rows if r.r > t.header_row]}
        rows = [r for r in view["rows"] if any(v != "" for v in r["c"].values())]
        if where:
            rows = table_ops._pick_rows({"columns": view["columns"], "rows": rows}, {"where": where})
            if not rows:
                raise sources.SourceError("条件に当たる行が 1 行もないので書き出していません")
        cols = table_ops._cols(view, columns) if columns else view["columns"]
        if not cols:
            raise sources.SourceError(f"シート「{t.sheet}」には列がありません")
    except (sources.SourceError, table_ops.OpError) as e:
        log.warning("csv export refused: %s", e)
        return {"ok": False, "reason": str(e)}
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([c["header"] for c in cols])
    w.writerows([r["c"].get(c["letter"], "") for c in cols] for r in rows)
    folder, _ = new_book.folder_and_name(s)
    stem = _BAD.sub("_", f"{Path(book_name).stem}_{t.sheet}").strip(" .")[:NAME_MAX] or "表"
    try:
        path = _write_new(folder, stem, ("\ufeff" + buf.getvalue()).encode("utf-8"))
    except OSError as e:
        log.warning("csv export: cannot write into %s: %r", folder, e)
        return {"ok": False, "reason": f"CSV を {folder} に書けません（{type(e).__name__}）。窓の文書のメニューの"
                                       "「表を書き出し…」で場所を選んで書き出せます"}
    return {"ok": True, "path": str(path), "sheet": t.sheet, "rows": len(rows), "columns": [c["header"] for c in cols]}


def chat_line(got: dict[str, Any]) -> str:
    if not got.get("ok"):
        return f"CSV は書き出していません: {got.get('reason', '')}"
    return f"シート「{got['sheet']}」を CSV にしました（見出しと {got['rows']} 行）: {got['path']}"
