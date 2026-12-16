"""comp-pad: 人が GUI で書き、AI が MCP で仕分け、双方が探せるまでを本物の stdio と HTTP で通す。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from comp_pad_app import board as B
from comp_pad_app import search as S
from comp_pad_app.attachments import Attachments


HUMAN_ONLY = {f"comp_pad_{n}" for n in ("add", "attach", "detach", "open", "ask_sort", "opened", "settings", "fetch_model")}


@asynccontextmanager
async def running_pad(home: Path, **env: str):
    """(AI の口, 人の GUI の口)。どちらもツール名と引数を渡すと結果の dict を返す。AI に届いた画像は `image` に入る。"""
    for old in home.rglob("instance.json"):  # 前の起動の接続先を掴まない
        old.unlink()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_pad_app", "--scratchpad", "--ui", "headless"],
        env={**os.environ, "COMP_APP_HOME": str(home), **env},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session, httpx.AsyncClient(timeout=30) as http:
        await session.initialize()
        tools = {t.name for t in (await session.list_tools()).tools}
        assert len(tools) == 8 and not tools & HUMAN_ONLY  # 人だけの操作は AI に見せない

        async def ai(name: str, /, **args):
            text, *images = (await session.call_tool(f"comp_pad_{name}", args)).content
            return {**json.loads(text.text), **({"image": base64.b64decode(images[0].data)} if images else {})}

        url = json.loads(next(home.rglob("instance.json")).read_text(encoding="utf-8"))["gui_url"].rstrip("/")
        token = re.search(r'comp-csrf-token"\s+content="([^"]+)"', (await http.get(url + "/")).text)[1]

        async def gui(name: str, /, **args):
            r = await http.post(f"{url}/api/tools/comp_pad_{name}", json=args, headers={"X-Comp-Token": token, "Origin": url})
            assert r.status_code == 200, r.text
            return r.json()["result"]

        yield ai, gui


@pytest.mark.asyncio
async def test_a_note_written_in_the_gui_is_sorted_by_the_ai_and_found_by_both(tmp_path):
    async with running_pad(tmp_path) as (ai, gui):
        first = await gui("add", text="A社との打ち合わせ。見積は来週まで")
        assert first["ok"] and first["category"] == "inbox" and not first["listening"]

        heard = await ai("listen", timeout=5)  # 待つ前に書かれたメモも届く
        assert heard["event"] == "human_message"
        assert first["id"] in heard["board_view"]

        sorted_ = await ai(
            "write", ops=[{"action": "update_entry", "id": first["id"], "category": "会議"}],
            base_revision=heard["revision"], reply="会議に入れました",
        )
        assert sorted_["ok"] and not sorted_["failures"]

        waiting = asyncio.create_task(ai("listen", timeout=20))  # 待っている間に書いたメモで起きる
        async with asyncio.timeout(15):
            while not (await gui("read"))["agent"]["listening"]:
                await asyncio.sleep(0.05)
        second = await gui("add", text="牛乳を買う")
        assert second["listening"]
        assert second["id"] in (await asyncio.wait_for(waiting, 10))["board_view"]

        by_word = await gui("entries", q="a社　見積")
        assert [(e["id"], e["category"]) for e in by_word["entries"]] == [(first["id"], "会議")]
        assert by_word["categories"] == [{"name": "inbox", "count": 1}, {"name": "会議", "count": 1}]
        assert [e["id"] for e in (await ai("entries"))["entries"]] == [second["id"], first["id"]]

    async with running_pad(tmp_path) as (ai, _gui):  # 起動し直しても残っている
        assert (await ai("entries", category="会議"))["total"] == 1


@pytest.mark.asyncio
async def test_empty_notes_are_refused(tmp_path):
    async with running_pad(tmp_path) as (ai, gui):
        refused = await gui("add", text="　 ")
        assert refused["code"] == "empty"
        assert (await gui("ask_sort"))["count"] == 0


def _box(*texts: str) -> dict:
    doc, _applied, failures = B.apply(B.empty(), [
        {"action": "add_entry", "id": f"m-{i}", "at": f"2026-0{i}-01T09:00:00+09:00", "text": t} for i, t in enumerate(texts, 1)
    ])
    assert not failures
    return doc


def test_sorting_and_rewriting_the_same_note_do_not_collide():
    doc = _box("下書き")
    assert not B.touches(doc, {"action": "update_entry", "id": "m-1", "category": "会議"}) & B.touches(
        doc, {"action": "update_entry", "id": "m-1", "text": "清書"})


def test_diff_and_restore_rebuild_the_other_side():
    old, new = _box("一", "二"), _box("一を直した")
    assert B.apply(json.loads(json.dumps(old)), B.diff(old, new))[0]["entries"] == new["entries"]
    back = B.restore(new, old, {"entry:m-2:text"})  # 消えたメモだけを戻し、本文の直しには触れない
    assert [(o["action"], o["id"]) for o in back] == [("add_entry", "m-2")]


def test_bad_ops_are_refused_with_a_reason():
    _doc, applied, failures = B.apply(_box("一"), [
        {"action": "update_entry", "id": "m-9", "category": "会議"},
        {"action": "update_entry", "id": "m-1", "category": "a/b"},
        {"action": "add_entry", "text": "図", "attachments": [{"file": "x.png"}]},
        {"action": "rename"},
    ])
    assert not applied and len(failures) == 4
    assert "attachments" in failures[2].reason


def test_a_box_saved_by_the_first_version_still_opens():
    saved = {"format": "comp-pad/1", "metadata": {"doc_id": "0123456789ab"}, "entries": [
        {"id": "m-0a1b2c3d", "at": "2026-12-16T19:06:00+09:00", "category": "会議", "text": "見積は来週まで", "attachments": []},
        {"id": "m-4e5f6071", "at": "2026-12-16T19:07:00+09:00", "category": "inbox", "text": "牛乳を買う", "attachments": []},
    ]}
    assert B.load(json.dumps(saved, ensure_ascii=False, indent=2).encode("utf-8")) == saved


def test_a_very_long_note_is_kept_whole_and_the_ai_sees_its_head(tmp_path):
    files = Attachments(lambda: tmp_path)
    long = "長い議事録。" * 40_000
    doc = _box(long)
    assert doc["entries"][0]["text"] == long
    view = S.render_for_llm(files, doc)
    assert len(view) < 5_000 and "comp_pad_read(focus='m-1')" in view
    assert long in S.render_for_llm(files, doc, "m-1")


def test_a_hand_written_file_gets_stable_ids():
    data = json.dumps({"entries": [{"text": "同じ"}, {"text": "同じ"}]}).encode()
    ids = [e["id"] for e in B.load(data)["entries"]]
    assert len(set(ids)) == 2 and ids == [e["id"] for e in B.load(data)["entries"]]


@pytest.mark.parametrize("bad", [{"month": "2026-1"}, {"kind": "video"}, {"q": "あ" * 201}])
def test_search_refuses_bad_filters(bad, tmp_path):
    assert not S.search(_box("一"), Attachments(lambda: tmp_path), **bad)["ok"]
