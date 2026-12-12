"""CSV を開く・CSV に書き出す・新しい xlsx に書き出す。

- `read_csv(path)`: 文字コード（UTF-8・UTF-8 BOM・cp932 の順）と区切り（, タブ ;）を推し、1 行目を見出しとして `xlsx_read.Table` にする
  （列の文字は A・B…、見出しの行は 1、データは 2 行目から）。
- `write_csv(table, path, encoding="utf-8-sig")`: 表を CSV に書く（全体を書き直す。一時ファイルに書いて置き換える）。
- `write_new_xlsx({シート名: table}, path)`: 新しいブックを作る（既存のブックには触らない＝壊す心配が無い）。
- 開く口: `comp_sheet_open` が .csv を受けたら `csv_to_book` で作業用の xlsx（処理の住み家）にして開く。
  書き戻しは作業用の xlsx に対して従来どおり。CSV へ戻す・xlsx に保存し直すのは人の道具 `comp_sheet_export_csv_dialog` / `comp_sheet_save_as`。
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused

from . import new_book, xlsx_read
from .xlsx_read import Column, Row, Table
from .xlsx_write import _col_name

_log = logging.getLogger(__name__)

SHEET = new_book.SHEET_NAME
DELIMS = ",\t;"
_BADSHEET = re.compile(r"[\[\]:*?/\\]")


def decode(raw: bytes) -> tuple[str, str]:
    """(文字列, 使った文字コード)。BOM 付き UTF-8 → UTF-8 → cp932。どれでも読めなければ UTF-8 で置換して読む（縮退・ログ）。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), "utf-8-sig"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("cp932"), "cp932"
    except UnicodeDecodeError:
        _log.warning("csv_io: neither utf-8 nor cp932; decoded as utf-8 with replacement")
        return raw.decode("utf-8", "replace"), "utf-8"


def sniff_delimiter(text: str) -> str:
    """区切りを推す。引用符の外の , タブ ; を先頭の行で数え、行ごとの個数が揃っているものを採る。無ければ ,。"""
    lines = [ln for ln in text.splitlines()[:20] if ln.strip()]
    if not lines:
        return ","
    best, best_score = ",", 0
    for d in DELIMS:
        counts = [len(row) - 1 for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=d)]
        first = counts[0] if counts else 0
        if first <= 0:
            continue
        score = first * (2 if all(c == first for c in counts) else 1) * 1000 + sum(1 for c in counts if c == first)
        if score > best_score:
            best, best_score = d, score
    return best


def parse(text: str, delimiter: str | None = None) -> list[list[str]]:
    csv.field_size_limit(max(csv.field_size_limit(), 1 << 24))
    d = delimiter or sniff_delimiter(text)
    return [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=d)]


def table_from_rows(rows: list[list[str]], sheet: str = SHEET) -> Table:
    width = max((len(r) for r in rows), default=0)
    head = rows[0] if rows else []
    cols = [Column(_col_name(i + 1), i + 1, (head[i] if i < len(head) else "").strip(), False) for i in range(width)]
    out = []
    for j, r in enumerate(rows[1:], start=2):
        vals = {_col_name(i + 1): v for i, v in enumerate(r) if v != ""}
        out.append(Row(j, False, vals))
    return Table(sheet, 1, cols, out)


def read_csv(path: str | Path) -> Table:
    p = Path(path)
    text, enc = decode(p.read_bytes())
    t = table_from_rows(parse(text))
    _log.info("csv_io: read %s (%s, %d rows x %d cols)", p.name, enc, len(t.rows), len(t.columns))
    return t


def table_rows(table: Table) -> list[list[str]]:
    """見出しの行＋データの行（列の並びは table.columns）。"""
    letters = [c.letter for c in table.columns]
    out = [[c.header for c in table.columns]]
    for r in table.rows:
        out.append([r.values.get(L, "") for L in letters])
    return out


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_csv(table: Table, path: str | Path, encoding: str = "utf-8-sig") -> None:
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows(table_rows(table))
    try:
        data = buf.getvalue().encode(encoding)
    except UnicodeEncodeError as e:
        raise ToolRefused(f"{encoding} で書けない文字があります（{e.reason}）。UTF-8 で書き出してください") from None
    _atomic_write(Path(path), data)
    _log.info("csv_io: wrote %s (%s, %d bytes)", Path(path).name, encoding, len(data))


def _sheet_names(names: list[str]) -> list[str]:
    out: list[str] = []
    for n in names:
        base = (_BADSHEET.sub("_", str(n)).strip("' ") or SHEET)[:31]
        cand, k = base, 2
        while cand.lower() in [x.lower() for x in out]:
            suffix = f" ({k})"
            cand = base[: 31 - len(suffix)] + suffix
            k += 1
        out.append(cand)
    return out


def write_new_xlsx(tables: dict[str, Table], path: str | Path) -> None:
    """新しいブックを作る（既存のブックを書き換えない）。値は文字のまま入れる（= で始まる文字も式にしない）。"""
    import openpyxl

    if not tables:
        raise ToolRefused("書き出す表がありません")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    wb.properties.creator = new_book.CREATOR
    for name, t in zip(_sheet_names(list(tables)), tables.values()):
        ws = wb.create_sheet(name)
        for i, row in enumerate(table_rows(t), start=1):
            for j, v in enumerate(row, start=1):
                if v != "":
                    c = ws.cell(row=i, column=j)
                    c.value = str(v)
                    c.data_type = "s"
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=str(p.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    _log.info("csv_io: wrote new xlsx %s (%d sheet(s))", p.name, len(tables))


# ---------------------------------------------------------------- 開く口・保存の道具


def csv_to_book(s: Any, csv_path: Path) -> Path:
    """CSV を作業用の xlsx（処理の住み家に新しく作る）にして、そのパスを返す。呼び手（comp_sheet_open）がそれを開く。
    元の CSV は `s.csv_source`（メモリ上）に控える。"""
    if s.run.get("running"):
        raise ToolRefused("いま流しています。止めてから別のブックを開いてください")
    try:
        t = read_csv(csv_path)
    except OSError as e:
        raise ToolRefused(f"CSV を読めません: {e}") from None
    if not t.columns:
        raise ToolRefused("CSV が空です")
    folder, _ = new_book.folder_and_name(s)
    dest = new_book.free_path(folder, csv_path.stem)
    write_new_xlsx({SHEET: t}, dest)
    s.csv_source = {"csv": str(csv_path), "book": str(dest)}
    s.app.logger.info("csv opened as work book %s (from %s)", dest.name, csv_path.name)
    return dest


def save_as(s: Any, path: str, format: str, encoding: str = "utf-8-sig") -> dict[str, Any]:
    from . import app as _app

    fmt = str(format or "").strip().lower().lstrip(".")
    if fmt not in ("csv", "xlsx"):
        raise ToolRefused("format は csv か xlsx です")
    s.sync()
    st = s.state
    if not st.get("book"):
        raise ToolRefused("開いている表がありません（先にブックか CSV を開く）")
    if s.run.get("running"):
        raise ToolRefused("いま流しています。止めてから書き出してください")
    _app._flush(s)  # 書き込み待ちを先にブックへ（書けなければ残る）
    src = getattr(s, "csv_source", None) or {}
    target = str(path or "").strip().strip('"')
    if not target:
        if fmt == "csv" and src.get("book") == st["book"]:
            target = src["csv"]  # 開いた CSV へ戻す
        else:
            raise ToolRefused("書き出す先のパスを指定してください")
    p = Path(target)
    if p.suffix.lower() != f".{fmt}":
        p = p.with_suffix(f".{fmt}")
    if not p.parent.is_dir():
        raise ToolRefused(f"書き出す先のフォルダがありません: {p.parent}")
    if p.exists() and os.path.samefile(p, st["book"]):
        raise ToolRefused("開いているブックそのものには書けません。別の名前にしてください")
    if fmt == "xlsx" and p.exists() and not new_book.made_here(p):
        raise ToolRefused(f"既にあるブックは上書きしません（人のブックかもしれません）: {p.name}")
    try:
        if not st.get("header_row"):
            st["header_row"] = xlsx_read.guess_header_row(st["book"], st["sheet"])
        t = xlsx_read.read_table(st["book"], st["sheet"], header_row=int(st["header_row"]))
    except (FileNotFoundError, KeyError) as e:
        raise ToolRefused(f"表を読めません: {e}") from None
    if fmt == "csv":
        write_csv(t, p, encoding)
    else:
        write_new_xlsx({st["sheet"] or SHEET: t}, p)
    s.app.logger.info("saved as %s (%d rows)", p.name, len(t.rows))
    return {"ok": True, "path": str(p), "format": fmt, "rows": len(t.rows), "pending": len(s.pending_writes)}


def register(app: Any, s: Any) -> None:
    @app.human_tool
    def comp_sheet_save_as(caller: str, path: str, format: str = "csv", encoding: str = "utf-8-sig") -> dict:
        """いま開いている表を CSV か新しい xlsx に書き出す（書き出し先は人が選んだパス。xlsx は新しいブックで、既にある人のブックは上書きしない）。
        format は csv／xlsx。CSV から開いた表で path が空なら元の CSV へ戻す。encoding は CSV の文字コード（既定 utf-8-sig・Excel 向けは cp932 も可）。"""
        return save_as(s, path, format, encoding)
