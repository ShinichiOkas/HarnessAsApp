"""新規の処理（ブックを開いていない）の表を、最初に行を書くときに新しい xlsx にする。

- 新規の処理は見出しの行だけ（`app._blank_table`）で、列は足した列（盤の欄 `added_cols`・`added_for=["",""]`）に在る。
  行（中身）は盤に入れない（`board.py`）ので、行を書く（貼る・セルを直す・AI が行を渡す・保存）とき、ここでブックを作る。
- 置き場は処理の住み家（ワークスペースのフォルダかスクラッチパッド）。住み家が実在しないフォルダや盤が無いときは
  data_dir のスクラッチパッドへ（縮退・ログに 1 行）。名前は処理の名前から（同じ名前があれば「 (2)」…を付け、上書きしない）。
- 空のブックは openpyxl で作り、足した列の見出しを 1 行目に入れる。作った後の書き込みは `xlsx_write.write_cells` のまま。
- 不変条件: ブックが空（""）のまま書き込み待ち（`pending_writes`）を作らない。書く口は先に `ensure_book` を呼ぶ。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused

from . import board as B

SHEET_NAME = "表"
_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _snapshot(s: Any) -> Any:
    try:
        return s.app.board.snapshot()
    except Exception:  # noqa: BLE001 — 盤を持たない形（試験の組み方）
        return None


def folder_and_name(s: Any) -> tuple[Path, str]:
    """新しいブックを置くフォルダと、名前の元（処理の名前）。"""
    snap = _snapshot(s)
    name = str(getattr(snap, "name", "") or "").strip() or "処理"
    home = getattr(snap, "home", None)
    if home is not None and getattr(home, "kind", "") in ("scratchpad", "workspace", "cowork"):
        return Path(home.folder), name
    s.app.logger.info("new book: the process home is %s; the book goes to the scratchpad of data_dir",
                      getattr(home, "kind", "none"))
    return Path(s.app.data_dir) / B.SCRATCHPAD, name


def free_path(folder: Path, name: str) -> Path:
    base = _BAD.sub("_", name).strip(" .") or "処理"
    p = folder / f"{base}.xlsx"
    n = 2
    while p.exists():
        p = folder / f"{base} ({n}).xlsx"
        n += 1
    return p


CREATOR = "comp-sheet"  # 作ったブックの印（docProps の作成者）。comp-sheet が作った表だけ丸ごと書き直してよい


def create(path: Path, headers: dict[str, str], sheet: str = SHEET_NAME, rows: list[list[str]] | None = None) -> None:
    """ブック（シート 1 枚）を作り、見出し（{列の文字: 見出し}）を 1 行目に、rows を 2 行目から入れる。
    一時ファイルに作ってから置き換える（途中で落ちても前のファイルが残る）。"""
    import os
    import tempfile

    import openpyxl

    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    wb.properties.creator = CREATOR
    for col, h in headers.items():
        ws[f"{col}1"] = str(h)
    for j, row in enumerate(rows or []):
        for i, v in enumerate(row):
            if v not in (None, ""):
                ws.cell(row=j + 2, column=i + 1, value=str(v))
    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=str(path.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _typed(v: Any) -> Any:
    """表の操作の値を型どおりに（xlsx_write の numbers=True と同じ: 数値に見える文字は数値・先頭が 0 の整数は文字・"=" は式）。"""
    from .xlsx_write import _NUM_RE

    s = str(v)
    if len(s) <= 15 and _NUM_RE.match(s):
        f = float(s)
        return int(f) if f.is_integer() and "." not in s and "e" not in s.lower() else f
    return s


_MADE = "made_sheets.json"  # ブックのパス → {シート名: 中身の指紋}（この道具が作ったブックの、集計が作ったシート）


def _made_key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _made_record(s: Any) -> dict[str, Any]:
    try:
        got = json.loads((Path(s.app.data_dir) / _MADE).read_text(encoding="utf-8"))
        if not isinstance(got, dict) or not all(isinstance(v, dict) for v in got.values()):
            raise ValueError("unexpected shape")
        return got
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        s.app.logger.warning("new book: degraded: %s not readable; no sheet is replaced: %r", _MADE, e)
        return {}


def _fingerprint(ws: Any) -> str:
    cells = [(c.coordinate, repr(c.value)) for row in ws.iter_rows() for c in row if c.value is not None]
    return hashlib.sha256(json.dumps(cells, ensure_ascii=False).encode("utf-8")).hexdigest()


def usable_aggregates(s: Any, path: Path | None, main: str, extra: list[dict[str, Any]]
                      ) -> tuple[list[dict[str, Any]], list[str]]:
    """集計のシート（`extra`）のうち、名前が使える物と、使えない理由。`path` は書き直すブック（新しく作るなら None）。
    置き換えてよいのは、集計が作ってから中身（値と式）が変わっていないシートだけで、その物には `replaced` を立てる。
    表そのもののシート（`main`）と、同じ回の前の集計の名前は使えない。"""
    if not extra:
        return extra, []
    import openpyxl

    from . import xlsx_add_sheet

    existing: list[str] = []
    own: set[str] = set()
    if path is not None:
        wb = openpyxl.load_workbook(path)
        existing = list(wb.sheetnames)
        made = _made_record(s).get(_made_key(path)) or {}
        own = {n for n, digest in made.items() if n in wb.sheetnames and _fingerprint(wb[n]) == digest}
    good: list[dict[str, Any]] = []
    reasons: list[str] = []
    taken = [main]
    for t in extra:
        name = str(t.get("sheet") or SHEET_NAME)
        why = xlsx_add_sheet.name_problem(name, existing + taken, own.difference(taken))
        if why:
            s.app.logger.warning("new book: an aggregate sheet name is already used; that sheet is not written")
            reasons.append(f"aggregate: {why}")
            continue
        if name in own:
            t["replaced"] = True
        taken.append(name)
        good.append(t)
    return good, reasons


def remember_sheets(s: Any, path: Path, extra: list[dict[str, Any]]) -> None:
    """書いた後の集計のシートの中身を控える（次に同じ名前で作り直してよいかの根拠）。控えられなければ次は断る。"""
    if not extra:
        return
    import openpyxl

    try:
        wb = openpyxl.load_workbook(path)
        record = _made_record(s)
        mine = record.setdefault(_made_key(path), {})
        mine.update({n: _fingerprint(wb[n]) for n in (str(t.get("sheet") or SHEET_NAME) for t in extra)
                     if n in wb.sheetnames})
        target = Path(s.app.data_dir) / _MADE
        tmp = target.with_name(_MADE + ".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)
    except (OSError, ValueError, KeyError) as e:
        s.app.logger.warning("new book: degraded: %s not written: %r", _MADE, e)


def rewrite_sheets(path: Path, tables: list[dict[str, Any]], drop: str = "") -> None:
    """comp-sheet が作ったブックの、シート（table_ops の表の形: sheet・header_row・columns・rows）を丸ごと書き直す。
    ほかのシートはそのまま残す。`drop` は名前を替えた前のシート（消す）。一時ファイルに書いてから置き換える。
    同じ名前のシートは消して書き直すので、呼ぶ前に `usable_aggregates` で確かめる。"""
    import tempfile

    import openpyxl

    wb = openpyxl.load_workbook(path)
    main = str(tables[0].get("sheet") or SHEET_NAME)
    if drop and any(n.casefold() == main.casefold() != drop.casefold() for n in wb.sheetnames):
        raise ToolRefused(f"同じ名前のシート「{main}」がもうあります。上書きしません（別の名前にしてください）")
    for t in tables:
        name = str(t.get("sheet") or SHEET_NAME)
        old = drop if drop and drop in wb.sheetnames and t is tables[0] else name
        idx = wb.sheetnames.index(old) if old in wb.sheetnames else len(wb.sheetnames)
        if old in wb.sheetnames:
            del wb[old]
        if name in wb.sheetnames:
            del wb[name]
        ws = wb.create_sheet(name, idx)
        hr = int(t.get("header_row") or 1)
        for c in t.get("columns") or []:
            if str(c.get("header") or "") != "":
                ws[f"{c['letter']}{hr}"] = str(c["header"])
        for row in t.get("rows") or []:
            for letter, v in (row.get("c") or {}).items():
                if v not in (None, ""):
                    ws[f"{letter}{row['r']}"] = _typed(v)  # "=…" は openpyxl が式として書く
    wb.properties.creator = CREATOR
    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=str(path.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def keep_generation(s: Any, path: Path, keep: int = 20) -> Path | None:
    """書き直す前のブックを世代として data_dir/generations へ写す（表の操作の取り消しの元）。"""
    import shutil
    import time

    if not path.is_file():
        return None
    folder = Path(s.app.data_dir) / "generations"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        dst = folder / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.{time.monotonic_ns() % 1000000:06d}{path.suffix}"
        shutil.copy2(path, dst)
        olds = sorted(folder.glob(f"{path.stem}.*{path.suffix}"))
        for p in olds[:-keep]:
            p.unlink(missing_ok=True)
        return dst
    except OSError as e:
        s.app.logger.warning("generation of %s not kept: %s", path.name, e)
        return None


def made_here(path: str | Path) -> bool:
    """comp-sheet が作ったブックか（docProps の作成者で見る）。読めなければ False（人のブックとして扱う）。"""
    import zipfile

    try:
        with zipfile.ZipFile(path) as z:
            core = z.read("docProps/core.xml").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return False
    return re.search(rf"<dc:creator(?:\s[^>]*)?>{CREATOR}</dc:creator>", core) is not None


def ensure_book(s: Any, why: str) -> str:
    """ブックが無ければ作って処理をそこへ向ける（ブック・シート・見出しの行＝1・足した列は見出しとしてブックへ）。返りはブックのパス。"""
    st = s.state
    if st.get("book"):
        return str(st["book"])
    if s.pending_writes:
        raise ToolRefused("書き込み待ちが残っています。書いてからにしてください")
    folder, name = folder_and_name(s)
    path = free_path(folder, name)
    added = dict(st.get("added_cols") or {})
    try:
        create(path, added)
    except OSError as e:
        s.app.logger.warning("new book: cannot create %s: %s", path, e)
        raise ToolRefused(f"新しいブックを作れません: {path}（{e}）") from None
    st.update({"book": str(path), "sheet": SHEET_NAME, "header_row": 1, "added_cols": {},
               "added_for": [str(path), SHEET_NAME], "headers": added})
    s.table = None
    s.bound = None
    s.save()
    s.app.logger.info("new book %s created for %s (columns %s)", path, why, ",".join(added) or "-")
    return str(path)
