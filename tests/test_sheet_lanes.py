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
