"""comp-sheet: workbooks named by path, and the free-creation lane (sync / watching), over real stdio MCP."""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from pathlib import Path

import httpx
import openpyxl
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def make_book(path: Path, rows: list[list[str]], sheet: str = "一覧") -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for row in rows:
        ws.append(row)
    wb.save(path)
    wb.close()


def cell(path: Path, addr: str, sheet: str = "一覧") -> object:
    wb = openpyxl.load_workbook(path)
    try:
        return wb[sheet][addr].value
    finally:
        wb.close()


class Server:
    """One headless comp-sheet process, driven as the AI (`ai`) and as a person in the GUI (`human`)."""

    def __init__(self, session: ClientSession, home: Path, gui: httpx.AsyncClient) -> None:
        self.session, self.home, self.gui = session, home, gui
        self.headers: dict[str, str] = {}
        self.url = ""

    async def raw(self, tool: str, **args: object):
        return await self.session.call_tool(f"comp_sheet_{tool}", args)

    async def ai(self, tool: str, **args: object) -> dict:
        res = await self.raw(tool, **args)
        assert not getattr(res, "is_error", getattr(res, "isError", False)), res.content
        return json.loads(res.content[0].text)

    async def human(self, tool: str, **args: object) -> dict:
        if not self.url:
            info = json.loads(next(self.home.rglob("instance.json")).read_text(encoding="utf-8"))
            self.url = info["gui_url"].rstrip("/")
            page = (await self.gui.get(f"{self.url}/")).text
            token = re.search(r'name="comp-csrf-token"\s+content="([^"]+)"', page).group(1)
            self.headers = {"X-Comp-Token": token, "Origin": self.url}
        res = await self.gui.post(f"{self.url}/api/tools/comp_sheet_{tool}", json=args, headers=self.headers)
        body = res.json()
        assert body["ok"] is True, body
        return body["result"]


@contextlib.asynccontextmanager
async def server(tmp_path: Path):
    home, work = tmp_path / "comp_home", tmp_path / "work"
    home.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_sheet_app", "--workspace", str(work), "--ui", "headless"],
        env={**os.environ, "COMP_APP_HOME": str(home), "COMP_APP_UI": "headless"},
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session, httpx.AsyncClient() as gui:
        await session.initialize()
        yield Server(session, home, gui)


@pytest.mark.asyncio
async def test_ai_reads_and_looks_up_a_workbook_by_path(tmp_path):
    other = tmp_path / "名簿.xlsx"
    make_book(other, [["ID", "氏名"], ["1", "山田"], ["2", "鈴木"]])
    async with server(tmp_path) as s:
        await s.ai("docs", action="new", name="照合")
        got = await s.ai("table", action="read", path=str(other))
        assert got["ok"] is True, got
        assert "山田" in got["tsv"] and got["sheet"] == "一覧"

        made = await s.ai("table", action="edit", ops=[
            {"op": "create_table", "sheet": "表", "columns": ["ID"], "rows": [["2"], ["1"]]},
            {"op": "lookup", "path": str(other), "key": "ID", "take": ["氏名"]},
        ])
        assert made["ok"] is True and not made["refused"], made
        assert cell(Path(made["book"]), "B2", "表") == "鈴木"

        missing = await s.ai("table", action="read", path=str(tmp_path / "無い.xlsx"))
        assert missing["ok"] is False and "見つかりません" in missing["reason"]


@pytest.mark.asyncio
async def test_a_persons_waiting_edit_survives_a_restart(tmp_path):
    async with server(tmp_path) as s:
        assert not list((tmp_path / "work").iterdir())  # starting is not using
        made = await s.ai("table", action="edit", ops=[
            {"op": "create_table", "sheet": "表", "columns": ["ID", "メモ"], "rows": [["1", "a"], ["2", "b"]]}])
        book = Path(made["book"])
        assert (tmp_path / "work" / "処理.json").is_file()
        lock = book.with_name("~$" + book.name)  # what Excel leaves beside an open workbook
        lock.touch()
        held = await s.human("edit_cell", addr="B2", value="人の値")
        assert held["pending"] == 1
        assert cell(book, "B2", "表") == "a"

    async with server(tmp_path) as s:
        lock.unlink()
        await s.ai("docs", action="new", name="別の処理")  # another document comes up first
        await s.human("status_gui")
        await s.ai("docs", action="open", name="処理")
        await s.human("status_gui")
        assert cell(book, "B2", "表") == "人の値"


@pytest.mark.asyncio
async def test_the_rules_reach_the_ai(tmp_path):
    rules = Path(__file__).parents[1] / "comp-sheet" / "comp_sheet_app" / "expertise" / "rules" / "sheet.md"
    async with server(tmp_path) as s:
        guide = (await s.session.read_resource("comp://comp-sheet/guide")).contents[0].text
        for line in rules.read_text(encoding="utf-8").splitlines():
            assert line.lstrip("# ") in guide


async def _made_table(s: Server) -> Path:
    made = await s.ai("table", action="edit", ops=[
        {"op": "create_table", "sheet": "表", "columns": ["ID", "メモ"], "rows": [["1", "a"], ["2", "b"]]}])
    return Path(made["book"])


def rewrite(path: Path, cells: dict[str, object], sheet: str = "表") -> None:
    """Change the workbook the way a script outside the app does."""
    wb = openpyxl.load_workbook(path)
    for addr, value in cells.items():
        wb[sheet][addr] = value
    wb.save(path)
    wb.close()


@pytest.mark.asyncio
async def test_outside_changes_show_up_and_keep_the_persons_edit(tmp_path):
    async with server(tmp_path) as s:
        book = await _made_table(s)
        await s.human("edit_cell", addr="B2", value="人の値")
        before = (await s.human("status_gui"))["table_rev"]
        assert (await s.human("status_gui"))["table_rev"] == before  # the app's own write is not an outside change

        rewrite(book, {"B3": "外の値"})
        assert "外で書き換えられています" in (await s.ai("read"))["board_view"]
        snap = await s.human("status_gui")  # what the page asks every few seconds
        assert snap["table_rev"] == before + 1 and "B2" in snap["human_cells"]
        table = (await s.human("table_data"))["table"]
        cells = {r["r"]: r["c"] for r in table["rows"]}
        assert cells[2]["B"] == "人の値" and cells[3]["B"] == "外の値"

        rewrite(book, {"A4": "3", "B4": "足した行"})
        got = await s.ai("table", action="sync")
        assert got["changed"] is True and got["row_count"] == 3 and got["issues"] == []
        assert got["human_edits_changed"] == {}
        assert "足した行" in (await s.ai("read"))["board_view"]
        assert (await s.ai("table", action="sync"))["changed"] is False


@pytest.mark.asyncio
async def test_sync_tells_when_a_persons_edit_was_replaced(tmp_path):
    async with server(tmp_path) as s:
        book = await _made_table(s)
        await s.human("edit_cell", addr="B2", value="人の値")
        rewrite(book, {"B2": "AI の値", "C1": "計", "C2": "=A2*2", "D2": "#REF!"})
        await s.human("status_gui")  # the page notices first; the AI must still be told
        got = await s.ai("table", action="sync")
        assert got["human_edits_changed"] == {"B2": {"was": "人の値", "now": "AI の値"}}
        assert any("計算済み" in i and "C2" in i for i in got["issues"])
        assert any("エラーの値" in i and "D2" in i for i in got["issues"])
        said = [ln["text"] for ln in (await s.ai("read"))["chat"]]
        assert sum("人の値" in text for text in said) == 1
        assert cell(book, "B2", "表") == "AI の値"  # sync itself writes nothing

        back = await s.ai("table", action="edit", sheet="表", ops=[
            {"op": "set_cells", "cells": {"B2": "人の値"}}])
        assert back["ok"] is True, back
        assert cell(book, "B2", "表") == "人の値"


@pytest.mark.asyncio
async def test_a_waiting_edit_lands_after_an_outside_change(tmp_path):
    async with server(tmp_path) as s:
        book = await _made_table(s)
        lock = book.with_name("~$" + book.name)
        lock.touch()
        await s.human("edit_cell", addr="B2", value="人の値")
        rewrite(book, {"B3": "Excel の値"})
        got = await s.ai("table", action="sync")
        assert got["pending_writes"] == 1 and got["human_edits_changed"] == {}
        lock.unlink()
        assert (await s.human("status_gui"))["pending"] == 0
        assert (cell(book, "B2", "表"), cell(book, "B3", "表")) == ("人の値", "Excel の値")


@pytest.mark.asyncio
async def test_sync_opens_a_workbook_the_ai_made_elsewhere(tmp_path):
    async with server(tmp_path) as s:
        first = await _made_table(s)
        other = tmp_path / "作り直し.xlsx"
        make_book(other, [["品目", "数"], ["りんご", "3"]], "売上")
        got = await s.ai("table", action="sync", path=str(other))
        assert (Path(got["book"]), got["sheet"], got["row_count"]) == (other, "売上", 1)
        assert "りんご" in (await s.ai("read"))["board_view"] and first.is_file()

        make_book(other, [["品目"], ["みかん"]], "新しい名前")  # the open sheet disappears
        again = await s.ai("table", action="sync")
        assert again["sheet"] == "新しい名前" and again["changed"] is True


async def _open_book(s: Server, name: str, book: Path) -> None:
    """A new process document whose board points at `book`, the way the AI sets it."""
    doc = (await s.ai("docs", action="new", name=name))["doc"]
    got = await s.ai("write", base_revision=doc["revision"], ops=[
        {"action": "set", "key": "book", "value": str(book)},
        {"action": "set", "key": "sheet", "value": "一覧"},
        {"action": "set", "key": "header_row", "value": 1},
    ])
    assert got["ok"] is True, got


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["book", "empty"])
async def test_waiting_edits_stay_with_their_book_across_a_restart(tmp_path, second):
    a, b = tmp_path / "A.xlsx", tmp_path / "B.xlsx"
    make_book(a, [["ID", "メモ"], ["1", "Aの元"]])
    make_book(b, [["ID", "メモ"], ["1", "Bの元"]])
    untouched = b.read_bytes()
    lock = a.with_name("~$" + a.name)
    async with server(tmp_path) as s:
        await _open_book(s, "処理A", a)
        lock.touch()
        assert (await s.human("edit_cell", addr="B2", value="Aへの直し"))["pending"] == 1
        if second == "book":
            await _open_book(s, "処理B", b)
            await s.human("table_data")  # what the page asks when the document changes
        else:
            await s.ai("docs", action="new", name="ブック無し")
            await s.human("table_data")
        await s.human("status_gui")

    async with server(tmp_path) as s:  # a new process: nothing is left in memory
        await s.ai("docs", action="open", name="処理B" if second == "book" else "ブック無し")
        await s.human("status_gui")
        assert cell(a, "B2") == "Aの元"  # still locked
        lock.unlink()
        await s.human("status_gui")
        assert (cell(a, "B2"), cell(b, "B2")) == ("Aへの直し", "Bの元")
        assert b.read_bytes() == untouched
        assert (await s.human("status_gui"))["pending"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [{}, {"B2": "前の版の待ち"}], ids=["no-waiting-edits", "waiting-edits"])
async def test_old_results_load_only_when_their_book_is_certain(tmp_path, pending):
    book = tmp_path / "A.xlsx"
    make_book(book, [["ID", "メモ"], ["1", "Aの元"]])
    untouched = book.read_bytes()
    async with server(tmp_path) as s:
        await _open_book(s, "処理A", book)
        await s.human("table_data")
    results = next((tmp_path / "comp_home").rglob("results.json"))
    results.write_text(json.dumps({
        "format": "comp-sheet-results/1", "book": str(book), "sheet": "一覧",
        "results": {"2": {"B": "試しの値"}}, "result_kind": {"2": "trial"}, "pending_writes": pending,
    }), encoding="utf-8")

    async with server(tmp_path) as s:
        await s.ai("docs", action="open", name="処理A")
        snap = await s.human("status_gui")
        said = [ln["text"] for ln in (await s.ai("read"))["chat"]]
        assert snap["pending"] == 0 and book.read_bytes() == untouched
        if pending:  # the old file may name the book that was opened later, so it is shown and not written
            assert sum("前の版の待ち" in text for text in said) == 1
            kept = json.loads(results.with_name("results.unclear.json").read_text(encoding="utf-8"))
            assert kept["pending_writes"] == pending
        else:
            assert snap["results"] == {"2": {"B": "試しの値"}} and not any("待っていた" in text for text in said)


@pytest.mark.asyncio
async def test_a_switched_book_is_not_compared_with_the_previous_books_edits(tmp_path):
    a, b = tmp_path / "A.xlsx", tmp_path / "B.xlsx"
    make_book(a, [["ID", "メモ"], ["1", "Aの元"], ["2", "Aの元"]])
    make_book(b, [["ID", "メモ"], ["1", "Bの元"], ["2", "Bの元"]])
    async with server(tmp_path) as s:
        await _open_book(s, "処理A", a)
        await s.human("edit_cell", addr="B2", value="書けた直し")
        a.with_name("~$" + a.name).touch()
        await s.human("edit_cell", addr="B3", value="待つ直し")
        await _open_book(s, "処理B", b)
        await s.human("table_data")
        got = await s.ai("table", action="sync")
        assert got["human_edits_changed"] == {} and got["pending_writes"] == 1


@pytest.mark.asyncio
async def test_waiting_edits_of_a_missing_book_are_kept_aside(tmp_path):
    a = tmp_path / "A.xlsx"
    make_book(a, [["ID", "メモ"], ["1", "Aの元"]])
    async with server(tmp_path) as s:
        await _open_book(s, "処理A", a)
        a.with_name("~$" + a.name).touch()
        await s.human("edit_cell", addr="B2", value="待つ直し")
    a.unlink()
    async with server(tmp_path) as s:
        await s.ai("docs", action="new", name="別の処理")
        assert (await s.human("status_gui"))["pending"] == 0
        assert any("A.xlsx が見つからない" in ln["text"] and "待つ直し" in ln["text"] for ln in (await s.ai("read"))["chat"])
    kept = next((tmp_path / "comp_home").rglob("results.unclear.json"))
    assert "待つ直し" in kept.read_text(encoding="utf-8")
