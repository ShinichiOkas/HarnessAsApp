"""comp-slide's free-creation lane over real stdio MCP: a deck rewritten outside the app reaches the board by itself."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pptx import Presentation


class Server:
    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def ai(self, tool: str, **args: object) -> dict:
        res = await self.session.call_tool(f"comp_slide_{tool}", args)
        assert not getattr(res, "is_error", getattr(res, "isError", False)), res.content
        return json.loads(res.content[0].text)

    async def board(self) -> tuple[int, str]:
        """The revision, and the board as the AI sees it."""
        got = await self.ai("read")
        return got["doc"]["revision"], got["board_view"]


@contextlib.asynccontextmanager
async def server(tmp_path: Path, **extra: str):
    home, work = tmp_path / "comp_home", tmp_path / "work"
    home.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_slide_app", "--workspace", str(work), "--ui", "headless"],
        env={**os.environ, "COMP_APP_HOME": str(home), "COMP_APP_UI": "headless", **extra},
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        yield Server(session)


def rewrite(path: Path, title: str) -> None:
    """Rebuild the deck the way a script outside the app does."""
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[0]).shapes.title.text = title
    prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = "二枚目"
    prs.save(path)


async def _until_slides(s: Server, count: int) -> tuple[int, str]:
    for _ in range(60):
        rev, view = await s.board()
        if f"PPTX: {count} 枚" in view:
            return rev, view
        await asyncio.sleep(0.25)
    raise AssertionError(f"the board never showed {count} slides: {view}")


@pytest.mark.asyncio
async def test_an_outside_rewrite_shows_up_once_and_own_writes_do_not(tmp_path):
    async with server(tmp_path) as s:
        await s.ai("docs", action="new", name="企画")
        await s.ai("write", base_revision=(await s.board())[0], ops=[
            {"action": "sb_set", "storyboard": [{"sb_id": "a", "title": "一枚だけ"}]}])
        built = await s.ai("deck", action="build_from_storyboard")
        pptx = Path(built["pptx_path"])
        await s.ai("preview", action="script", sub_action="set", slide_no=1, text="台本")
        settled, _ = await s.board()
        await asyncio.sleep(5)  # two rounds of the watch
        assert (await s.board())[0] == settled  # what the app wrote itself is not news

        rewrite(pptx, "外で作った表紙")
        rev, view = await _until_slides(s, 2)
        assert "外で作った表紙" in view
        assert len(list((tmp_path / "comp_home").rglob("previews/*/slide_*.png"))) == 2
        await asyncio.sleep(5)
        assert (await s.board())[0] == rev  # reflected once


@pytest.mark.asyncio
async def test_a_half_written_deck_is_picked_up_when_it_is_whole(tmp_path):
    async with server(tmp_path) as s:
        await s.ai("docs", action="new", name="企画")
        pptx = Path((await s.ai("deck", action="sync"))["pptx_path"])
        whole = tmp_path / "whole.pptx"
        rewrite(whole, "完成")
        data = whole.read_bytes()
        pptx.write_bytes(data[: len(data) // 2])
        before, _ = await s.board()
        await asyncio.sleep(3)
        assert (await s.board())[0] == before
        pptx.write_bytes(data)
        await _until_slides(s, 2)


@pytest.mark.asyncio
async def test_the_watch_can_be_turned_off_and_exports_go_to_the_home(tmp_path):
    async with server(tmp_path, COMP_SLIDE_WATCH="0") as s:
        await s.ai("docs", action="new", name="企画")
        pptx = Path((await s.ai("deck", action="sync"))["pptx_path"])
        rewrite(pptx, "外")
        await asyncio.sleep(5)
        assert "PPTX: 2 枚" not in (await s.board())[1]
        assert (await s.ai("deck", action="sync"))["slide_count"] == 2

        out = Path((await s.ai("deck", action="export_pptx"))["output_path"])
        assert out.parent == tmp_path / "work" / "exports" and len(Presentation(str(out)).slides) == 2
        chosen = tmp_path / "別の場所" / "提出"
        got = await s.ai("deck", action="export_pptx", output_path=str(chosen))
        assert Path(got["output_path"]) == chosen.with_suffix(".pptx") and got["size"] > 0


@pytest.mark.asyncio
async def test_replacing_the_deck_keeps_the_previous_one(tmp_path):
    async with server(tmp_path) as s:
        await s.ai("docs", action="new", name="企画")
        pptx = Path((await s.ai("deck", action="sync"))["pptx_path"])
        rewrite(pptx, "人が PowerPoint で直した")
        new = tmp_path / "new.pptx"
        rewrite(new, "AI の作り直し")
        for args in ({"action": "sync", "source_path": str(new)}, {"action": "import_pptx", "source_path": str(new)}):
            got = await s.ai("deck", **args)
            kept = Presentation(got["previous_pptx"])
            assert kept.slides[0].shapes.title.text == "人が PowerPoint で直した"
            assert Presentation(str(pptx)).slides[0].shapes.title.text == "AI の作り直し"
            rewrite(pptx, "人が PowerPoint で直した")
        await s.ai("write", base_revision=(await s.board())[0], ops=[
            {"action": "sb_set", "storyboard": [{"sb_id": "a", "title": "一枚だけ"}]}])
        got = await s.ai("deck", action="build_from_storyboard")
        assert len(Presentation(got["previous_pptx"]).slides) == 2 and got["slide_count"] == 1
        assert got["storyboard"][0]["state"] == "generated" and got["storyboard"][0]["slide_id"]


@pytest.mark.asyncio
async def test_a_card_edited_while_the_deck_is_built_keeps_the_edit(tmp_path, monkeypatch):
    from comp_slide_app import app as A

    monkeypatch.setenv("COMP_APP_DATA_DIR", str(tmp_path / "data"))
    app = A.build_app()
    await app.whiteboard_instance.start()
    try:
        await app.home.new_doc("企画")
        board = app.board
        await board.apply([{"action": "sb_set", "storyboard": [{"sb_id": "a", "title": "甲"}, {"sb_id": "b", "title": "乙"}]}],
                          board.snapshot().revision, by="agent")
        commit = A._commit_deck_summary

        async def slow(*args, **kwargs):
            await board.apply([{"action": "sb_update", "sb_id": "a", "patch": {"title": "人の題"}}],
                              board.snapshot().revision, by="human")
            return await commit(*args, **kwargs)

        monkeypatch.setattr(A, "_commit_deck_summary", slow)
        got = await A._build_from_storyboard_impl(app, caller="agent", renderer="pillow")
        cards = {c["sb_id"]: c for c in board.snapshot().doc["storyboard"]}
        assert cards["a"]["title"] == "人の題" and cards["b"]["state"] == "generated"
        assert got["kept_human_cards"] == ["a"]
        assert got["storyboard"][0]["title"] == "人の題" and got["revision"] == board.snapshot().revision
    finally:
        await app.whiteboard_instance.stop()


@pytest.mark.asyncio
async def test_a_deck_open_elsewhere_is_refused_with_the_reason_and_stays_as_it_was(tmp_path):
    async with server(tmp_path) as s:
        await s.ai("docs", action="new", name="企画")
        pptx = Path((await s.ai("deck", action="sync"))["pptx_path"])
        new = tmp_path / "new.pptx"
        rewrite(new, "新しい版")
        before = pptx.read_bytes()
        with open(pptx, "rb"):  # no delete sharing, as PowerPoint holds it
            for args in (
                {"action": "import_pptx", "source_path": str(new)},
                {"action": "operations", "operations": [{"action": "add_slide", "layout": {"name": "Blank"}}]},
            ):
                got = await s.ai("deck", **args)
                assert got["ok"] is False and "PowerPoint 等で開いている" in got["message"], got
        assert pptx.read_bytes() == before
