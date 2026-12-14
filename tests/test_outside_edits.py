"""Outside writes of a document file: what a person saved survives a stale copy, and a real outside edit still applies."""
from __future__ import annotations

import contextlib
import asyncio
import json
import os
import random

import pytest
from comp_graph_app.app import ROOT as GRAPH_ROOT
from comp_graph_app.app import WHITEBOARD_KWARGS as GRAPH_KWARGS
from comp_graph_app.app import build_app as build_graph
from comp_slide_app import store as SLIDE
from comp_slide_app.app import build_app as build_slide
from comp_write_app.app import build_app as build_write

from comp_sdk import App
from comp_sdk import markdown_board as MB
from comp_sdk.markdown_app import MarkdownFiles


class Desk:
    """One open document with a person at the GUI, an AI at the MCP tools, and somebody writing the file."""

    def __init__(self, app, path) -> None:
        self.app, self.path = app, path

    @property
    def doc(self):
        return self.app.board.snapshot().doc

    async def edit(self, *ops, by="human") -> None:
        res = await self.app.board.apply(list(ops), self.app.board.revision, by=by)
        assert res.ok and not res.failures, res
        await self.app.home.save_now()

    def copy(self) -> str:
        return self.path.read_bytes().decode("utf-8")

    async def outside(self, text: str) -> None:
        """Somebody overwrites the file; the app notices and settles (the merged board is back on disk)."""
        self.path.write_bytes(text.encode("utf-8"))
        await self.app.home.check_external()
        await self.app.home.save_now()

    def told(self) -> str:
        """What both the person (notice) and the AI (chat) were told about the last outside write."""
        chat = [ln.text for ln in self.app.whiteboard_instance.chat.lines_since(0) if ln.speaker == "system"]
        notice = self.app.home.notice
        assert (notice.text if notice else "") == (chat[-1] if chat else "")
        return chat[-1] if chat else ""


@contextlib.asynccontextmanager
async def _open(build, tmp_path, suffix):
    work = tmp_path / "work"
    work.mkdir()
    app = build(environ={"COMP_APP_HOME": str(tmp_path / "home"), "COMP_APP_WORKSPACE": str(work), "COMP_APP_UI": "headless"})
    wb = app.whiteboard_instance
    await wb.start()
    try:
        await app.home.new_doc("d", by="human")
        yield Desk(app, work / f"d{suffix}")
    finally:
        await wb.stop()


# ----------------------------------------------------------------------
# comp-graph
# ----------------------------------------------------------------------
@pytest.fixture
def graph(tmp_path):
    @contextlib.asynccontextmanager
    async def start():
        async with _open(build_graph, tmp_path, ".json") as d:
            await d.edit(*(node(n) for n in "ab"), by="agent")
            yield d

    return start


def node(nid, **kw):
    return {"action": "add_node", "target_id": nid, "label": nid.upper(), "x": 0, "y": 0, **kw}


def label(nid, text):
    return {"action": "update_node", "target_id": nid, "label": text}


def labels(doc) -> dict[str, str]:
    return {n["id"]: n["label"] for n in doc["nodes"]}


def rewrite(text: str, change) -> str:
    doc = json.loads(text)
    change(doc)
    return json.dumps(doc, ensure_ascii=False, indent=2)


def drop_node(nid):
    return lambda doc: doc.update(nodes=[n for n in doc["nodes"] if n["id"] != nid])


def set_label(nid, text):
    return lambda doc: next(n for n in doc["nodes"] if n["id"] == nid).update(label=text)


def add_node(nid):
    return lambda doc: doc["nodes"].append({**doc["nodes"][0], "id": nid, "label": nid.upper()})


@pytest.mark.asyncio
async def test_graph_stale_copy_keeps_the_saved_human_edit_and_the_outside_change(graph):
    async with graph() as d:
        stale = d.copy()
        await d.edit(label("a", "人が直した"))
        await d.outside(rewrite(stale, add_node("c")))
        assert labels(d.doc) == {"a": "人が直した", "b": "B", "c": "C"}
        assert json.loads(d.copy())["nodes"][0]["label"] == "人が直した"
        assert "古い" in d.told()


@pytest.mark.asyncio
async def test_graph_exact_old_copy_changes_nothing_and_tells_the_person_and_the_ai(graph):
    async with graph() as d:
        stale = d.copy()
        await d.edit(label("a", "人が直した"))
        await d.app.whiteboard_instance.read("agent")
        saved = d.copy()
        await d.outside(stale)
        assert labels(d.doc)["a"] == "人が直した" and d.copy() == saved
        assert "古い" in d.told()
        seen_by_ai = await d.app.whiteboard_instance.read("agent", chat_since=10**6)
        assert d.told() in json.dumps(seen_by_ai["others_since"], ensure_ascii=False)


@pytest.mark.asyncio
async def test_graph_edit_made_from_the_current_copy_applies_without_a_word(graph):
    async with graph() as d:
        await d.edit(label("a", "人が直した"))
        await d.outside(rewrite(d.copy(), drop_node("b")))
        assert labels(d.doc) == {"a": "人が直した"} and d.told() == ""


@pytest.mark.asyncio
async def test_graph_writer_can_take_back_more_than_the_person_changed(graph):
    async with graph() as d:
        before = d.copy()
        await d.outside(rewrite(rewrite(d.copy(), add_node("c")), add_node("e")))
        await d.edit(label("a", "人"))
        current = d.copy()
        await d.outside(rewrite(rewrite(current, drop_node("c")), drop_node("e")))
        assert labels(d.doc) == {"a": "人", "b": "B"} and d.told() == ""
        assert before != d.copy()


@pytest.mark.asyncio
async def test_graph_stale_copy_neither_removes_nor_revives_what_the_person_did(graph):
    async with graph() as d:
        stale = d.copy()
        await d.edit(node("h"))
        await d.edit({"action": "delete_node", "target_id": "b"})
        await d.outside(rewrite(stale, add_node("c")))
        assert set(labels(d.doc)) == {"a", "h", "c"}
        assert "ユーザー" in d.told() or "人" in d.told()


@pytest.mark.asyncio
async def test_graph_undoing_only_the_last_human_edit_looks_stale_and_is_surfaced(graph):
    """Indistinguishable from a stale copy: the person's node stays, both are told, and a board op removes it."""
    async with graph() as d:
        await d.edit(node("h"))
        await d.outside(rewrite(d.copy(), drop_node("h")))
        assert "h" in labels(d.doc) and "盤の操作" in d.told()
        await d.edit({"action": "delete_node", "target_id": "h"}, by="agent")
        assert "h" not in labels(d.doc)


@pytest.mark.asyncio
async def test_graph_third_value_for_the_same_field_applies_and_names_the_revision_it_replaced(graph):
    async with graph() as d:
        await d.edit(label("a", "人が直した"))
        rev = d.app.board.revision
        await d.outside(rewrite(d.copy(), set_label("a", "AI の案")))
        assert labels(d.doc)["a"] == "AI の案"
        assert "上書き" in d.told() and f"rev {rev}" in d.told()
        assert labels(d.app.board.doc_at(rev))["a"] == "人が直した"


@pytest.mark.asyncio
async def test_graph_stale_change_to_the_field_the_person_changed_is_not_applied(graph):
    async with graph() as d:
        stale = d.copy()
        await d.edit(label("a", "人が直した"))
        await d.edit(label("b", "人も直した"))
        await d.outside(rewrite(rewrite(stale, set_label("a", "AI の案")), add_node("c")))
        assert labels(d.doc) == {"a": "人が直した", "b": "人も直した", "c": "C"}
        assert "当てていません" in d.told()


@pytest.mark.asyncio
async def test_graph_writer_who_never_rereads_keeps_adding(graph):
    async with graph() as d:
        mine = d.copy()
        await d.edit(label("a", "人が直した"))
        for nid in "cef":
            mine = rewrite(mine, add_node(nid))
            await d.outside(mine)
        await d.edit(label("b", "人も直した"))
        await d.outside(rewrite(mine, drop_node("c")))
        assert labels(d.doc) == {"a": "人が直した", "b": "人も直した", "e": "E", "f": "F"}
        assert "当てていません" not in d.told()


@pytest.mark.asyncio
async def test_graph_unsaved_human_edit_survives(graph):
    async with graph() as d:
        stale = d.copy()
        await d.app.board.apply([label("a", "保存前")], d.app.board.revision, by="human")
        await d.outside(rewrite(stale, add_node("c")))
        assert labels(d.doc) == {"a": "保存前", "b": "B", "c": "C"}


@pytest.mark.asyncio
async def test_graph_after_the_person_undid_something_a_fresh_edit_applies(graph):
    async with graph() as d:
        await d.edit(label("a", "やめた"))
        await d.app.board.undo(by="human")
        await d.app.home.save_now()
        await d.outside(rewrite(d.copy(), drop_node("b")))
        assert labels(d.doc) == {"a": "A"} and d.told() == ""


@pytest.mark.asyncio
async def test_graph_human_edit_during_the_import_is_still_saved(graph, monkeypatch):
    async with graph() as d:
        find = d.app.board._outside_base
        loop = asyncio.get_running_loop()

        def slow(*args):  # runs in a worker thread, so the person can edit meanwhile
            found = find(*args)
            edit = d.app.board.apply([label("a", "取り込みの最中")], d.app.board.revision, by="human")
            asyncio.run_coroutine_threadsafe(edit, loop).result(5)
            return found

        monkeypatch.setattr(d.app.board, "_outside_base", slow)
        d.path.write_bytes(rewrite(d.copy(), add_node("c")).encode())
        await d.app.home.check_external()
        snap = d.app.board.snapshot()
        assert snap.saved.revision < snap.revision  # the file does not hold the person's edit yet
        await d.app.home.save_now()
        assert labels(d.doc) == labels(json.loads(d.copy())) == {"a": "取り込みの最中", "b": "B", "c": "C"}


@pytest.mark.asyncio
async def test_graph_changing_a_node_the_person_added_is_not_taken_for_an_old_copy(graph):
    async with graph() as d:
        await d.edit(node("h"))
        await d.outside(rewrite(d.copy(), set_label("h", "言い直した")))
        assert labels(d.doc)["h"] == "言い直した" and "古い" not in d.told()


@pytest.mark.asyncio
async def test_graph_outside_write_with_the_same_size_and_time_stamp_is_noticed(graph):
    async with graph() as d:
        stamp = d.path.stat()
        d.path.write_bytes(rewrite(d.copy(), set_label("a", "Z")).encode())
        os.utime(d.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert d.path.stat().st_size == stamp.st_size
        await d.app.home.check_external()
        assert labels(d.doc)["a"] == "Z"


@pytest.mark.asyncio
async def test_graph_random_interleaving_loses_nothing(graph):
    """People and an outside writer change different nodes; the writer's copy is some number of edits behind."""
    rnd = random.Random(7)
    async with graph() as d:
        await d.edit(*(node(f"n{i}") for i in range(12)), by="agent")
        want = labels(d.doc)
        copies = [d.copy()]
        for step in range(60):
            nid = rnd.choice([n for n in want if n.startswith("n")])
            if rnd.random() < 0.6:
                want[nid] = f"人{step}"
                await d.edit(label(nid, want[nid]))
                copies.append(d.copy())
                continue
            text = copies[max(0, len(copies) - 1 - rnd.randrange(4))]
            new = f"x{step}"
            await d.outside(rewrite(text, add_node(new)))
            want[new] = new.upper()
            assert labels(d.doc) == want, step
            copies = [d.copy()]


# ----------------------------------------------------------------------
# A Markdown app (comp-write)
# ----------------------------------------------------------------------
TEXT = "# 題\n\n一つ目。\n\n二つ目。\n\n三つ目。\n"


@pytest.fixture
def write(tmp_path):
    @contextlib.asynccontextmanager
    async def start():
        async with _open(build_write, tmp_path, ".md") as d:
            await d.edit(*MB.diff(d.doc, MB.from_text(TEXT)), by="agent")
            assert d.copy() == TEXT
            yield d

    return start


def para(doc, text) -> str:
    return next(b["id"] for b in doc["blocks"] if b["text"] == text)


@pytest.mark.asyncio
async def test_markdown_stale_copy_keeps_the_saved_human_edit_and_the_outside_change(write):
    async with write() as d:
        await d.edit({"action": "replace", "id": para(d.doc, "一つ目。"), "text": "人が直した。"})
        await d.outside(TEXT.replace("三つ目。", "AI が直した。"))
        assert d.copy() == "# 題\n\n人が直した。\n\n二つ目。\n\nAI が直した。\n"
        assert "古い" in d.told()


@pytest.mark.asyncio
async def test_sync_of_a_stale_copy_keeps_the_human_edit(write, tmp_path):
    async with write() as d:
        files = MarkdownFiles(d.app, max_bytes=10**6)
        outside = tmp_path / "draft.md"
        await d.edit({"action": "replace", "id": para(d.doc, "一つ目。"), "text": "人が直した。"})
        outside.write_bytes(TEXT.replace("三つ目。", "AI が直した。").encode())
        await files.sync(str(outside))
        assert MB.text_of(d.doc) == "# 題\n\n人が直した。\n\n二つ目。\n\nAI が直した。\n"


@pytest.mark.asyncio
async def test_markdown_stale_copy_neither_removes_nor_revives_paragraphs(write):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "人が足した。"})
        await d.edit({"action": "delete", "id": para(d.doc, "二つ目。")})
        await d.outside(TEXT.replace("三つ目。", "AI が直した。"))
        assert d.copy() == "# 題\n\n一つ目。\n\n人が足した。\n\nAI が直した。\n"


@pytest.mark.asyncio
async def test_markdown_writer_who_never_rereads_does_not_duplicate_paragraphs(write):
    async with write() as d:
        await d.edit({"action": "replace", "id": para(d.doc, "一つ目。"), "text": "人が直した。"})
        mine = TEXT + "\n追記 1。\n"
        await d.outside(mine)
        await d.outside(mine.replace("追記 1。", "追記 1 改。") + "\n追記 2。\n")
        assert d.copy() == "# 題\n\n人が直した。\n\n二つ目。\n\n三つ目。\n\n追記 1 改。\n\n追記 2。\n"


@pytest.mark.asyncio
async def test_markdown_rewrite_from_scratch_applies_and_names_what_it_replaced(write):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "人が足した。"})
        rev = d.app.board.revision
        await d.outside("# 別の題\n\n書き直した本文。\n\n続き。\n")
        assert d.copy() == "# 別の題\n\n書き直した本文。\n\n続き。\n"
        assert "上書き" in d.told() and f"rev {rev}" in d.told()


@pytest.mark.asyncio
@pytest.mark.parametrize("reworded", ["人が足した段落。", "人が足した長めの段落。\n続きの行。", "人が足した長めの段落をもう少し続けて書く。"])
async def test_markdown_rewording_what_the_person_added_leaves_one_paragraph(write, reworded):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "人が足した長めの段落。"})
        await d.outside(d.copy().replace("人が足した長めの段落。", reworded))
        assert d.copy() == TEXT.replace("一つ目。", "一つ目。\n\n" + reworded)
        assert "古い" not in d.told() and "上書き" in d.told()


@pytest.mark.asyncio
async def test_markdown_unrelated_text_in_place_of_the_added_paragraph_keeps_both(write):
    """Indistinguishable from an old copy with a paragraph of its own at the same place."""
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "締め切りは金曜日です。"})
        await d.outside(d.copy().replace("締め切りは金曜日です。", "Something else entirely."))
        assert {"締め切りは金曜日です。", "Something else entirely."} <= {b["text"] for b in d.doc["blocks"]}
        assert "古い" in d.told()


@pytest.mark.asyncio
async def test_markdown_rewording_the_added_paragraph_and_its_neighbours_leaves_no_double(write):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "人が足した長めの段落。"})
        new = "# 題\n\n一つ目を直した。\n\n人が足した長めの段落を直した。\n\n二つ目を直した。\n\n三つ目。\n"
        await d.outside(new)
        assert d.copy() == new


@pytest.mark.asyncio
async def test_markdown_both_append_to_the_end(write):
    async with write() as d:
        stale = d.copy()
        await d.edit({"action": "insert", "after": para(d.doc, "三つ目。"), "text": "締め切りは金曜日です。"})
        await d.outside(stale + "\n参考文献を追記しました。\n")
        assert {"締め切りは金曜日です。", "参考文献を追記しました。"} <= {b["text"] for b in d.doc["blocks"]}
        assert "古い" in d.told()


@pytest.mark.asyncio
async def test_markdown_rewrite_of_a_draft_typed_step_by_step_is_not_doubled(write):
    async with write() as d:
        for i in range(5):
            last = d.doc["blocks"][-1]["id"]
            await d.edit({"action": "insert", "after": last, "text": f"下書きの{'甲乙丙丁戊'[i]}について考えたこと。"})
        new = "# 題\n\n" + "\n\n".join(f"Section {i}: rewritten in English from scratch." for i in range(6)) + "\n"
        await d.outside(new)
        assert d.copy() == new and "上書き" in d.told()


@pytest.mark.asyncio
async def test_markdown_ai_rewords_by_tool_what_the_person_added_then_edits_the_file(write):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "人が足した。"})
        await d.edit({"action": "replace", "id": para(d.doc, "人が足した。"), "text": "AI が整えた。"}, by="agent")
        await d.outside(d.copy().replace("三つ目。", "外で直した。"))
        assert d.copy() == "# 題\n\n一つ目。\n\nAI が整えた。\n\n二つ目。\n\n外で直した。\n" and d.told() == ""


@pytest.mark.asyncio
async def test_markdown_what_the_ai_wrote_can_be_deleted_in_an_editor(write):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "AI が足した。"}, by="agent")
        await d.outside(d.copy().replace("AI が足した。\n\n", ""))
        assert d.copy() == TEXT and d.told() == ""


@pytest.mark.asyncio
async def test_markdown_two_outside_writers_with_old_copies_both_get_through(write):
    async with write() as d:
        await d.edit({"action": "replace", "id": para(d.doc, "一つ目。"), "text": "人が直した。"})
        await d.outside(TEXT + "\n甲の追記。\n")
        await d.outside(TEXT.replace("二つ目。", "乙が直した。"))
        assert {"人が直した。", "甲の追記。", "乙が直した。", "三つ目。"} <= {b["text"] for b in d.doc["blocks"]}


@pytest.mark.asyncio
async def test_markdown_random_interleaving_loses_nothing(write):
    rnd = random.Random(11)
    async with write() as d:
        want = [f"段落 {i} の元の文。" for i in range(10)]
        await d.outside("\n\n".join(want) + "\n")
        copies = [list(want)]
        for step in range(60):
            i = rnd.randrange(10)
            human = rnd.random() < 0.6
            seen = want if human else copies[max(0, len(copies) - 1 - rnd.randrange(4))]
            new = f"{'人' if human else '外'}の {step} 回目の文。"
            if human:
                await d.edit({"action": "replace", "id": d.doc["blocks"][i]["id"], "text": new})
                want[i] = new
                copies.append(list(want))
            elif seen[i] == want[i] and want[i][0] != "人":  # the same paragraph as a person is a conflict, tested above
                await d.outside("\n\n".join([*seen[:i], new, *seen[i + 1 :]]) + "\n")
                want[i] = new
                copies = [list(want)]
            assert [b["text"] for b in d.doc["blocks"]] == want, step


@pytest.mark.asyncio
async def test_markdown_paragraph_deleted_from_the_current_copy_goes_away(write):
    async with write() as d:
        await d.edit({"action": "replace", "id": para(d.doc, "一つ目。"), "text": "人が直した。"})
        await d.outside(d.copy().replace("二つ目。\n\n", ""))
        assert d.copy() == "# 題\n\n人が直した。\n\n三つ目。\n" and d.told() == ""


@pytest.mark.asyncio
async def test_sync_tells_what_it_kept_and_a_second_sync_continues(write, tmp_path):
    async with write() as d:
        files, outside = MarkdownFiles(d.app, max_bytes=10**6), tmp_path / "draft.md"
        outside.write_bytes((TEXT + "\n下書き。\n").encode())
        assert "kept" not in await files.sync(str(outside))
        await d.edit({"action": "replace", "id": para(d.doc, "一つ目。"), "text": "人が直した。"})
        rev = d.app.board.revision
        res = await files.sync(str(outside))
        assert res["changed"] is False and [k["revision"] for k in res["kept"]] == [rev] and res["message"] == d.told()
        for n in "12":
            outside.write_bytes(outside.read_bytes() + f"\n追記 {n}。\n".encode())
            assert (await files.sync(str(outside)))["changed"] is True
        assert MB.text_of(d.doc) == (
            "# 題\n\n人が直した。\n\n二つ目。\n\n三つ目。\n\n下書き。\n\n追記 1。\n\n追記 2。\n"
        )


@pytest.mark.asyncio
async def test_sync_after_the_ai_reworded_by_tool_what_the_person_added(write, tmp_path):
    async with write() as d:
        await d.edit({"action": "insert", "after": para(d.doc, "一つ目。"), "text": "締め切りは金曜日です。"})
        await d.edit({"action": "replace", "id": para(d.doc, "締め切りは金曜日です。"), "text": "Due Friday."}, by="agent")
        outside = tmp_path / "draft.md"
        outside.write_bytes(d.copy().replace("三つ目。", "外で直した。").encode())
        res = await MarkdownFiles(d.app, max_bytes=10**6).sync(str(outside))
        assert MB.text_of(d.doc) == "# 題\n\n一つ目。\n\nDue Friday.\n\n二つ目。\n\n外で直した。\n" and "kept" not in res


# ----------------------------------------------------------------------
# The merge is the SDK's, not the app's
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_slide_board_file_keeps_the_human_edit(tmp_path):
    async with _open(build_slide, tmp_path, ".json") as d:
        stale = d.copy()
        await d.edit({"action": "set", "key": "goal", "value": "人の目的"})
        await d.outside(rewrite(stale, lambda doc: doc.update(audience="AI の想定読者")))
        assert (d.doc["goal"], d.doc["audience"]) == ("人の目的", "AI の想定読者")


@pytest.mark.asyncio
async def test_slide_cards_are_merged_one_by_one(tmp_path):
    def titles(d):
        return [c["title"] for c in d.doc["storyboard"]]

    async with _open(build_slide, tmp_path, ".json") as d:
        await d.edit({"action": "sb_set", "storyboard": [{"sb_id": i, "title": i.upper()} for i in "abc"]}, by="agent")
        stale, rev = d.copy(), d.app.board.revision
        await d.edit({"action": "sb_update", "sb_id": "a", "patch": {"title": "人が直した"}})
        await d.outside(rewrite(stale, lambda doc: doc["storyboard"].append({"sb_id": "x", "title": "X"})))
        assert titles(d) == ["人が直した", "B", "C", "X"] and "古い" in d.told()
        whole = {"action": "sb_set", "storyboard": [{"sb_id": "a", "title": "A"}]}
        assert (await d.app.board.apply([whole], rev, by="agent")).ok is False  # the write tool sees the clash too


def test_slide_diff_rebuilds_any_storyboard():
    rnd = random.Random(3)
    for _ in range(300):
        old, new = ([{"sb_id": i, "title": rnd.choice("xyz")} for i in rnd.sample("abcdefg", rnd.randrange(8))] for _ in "12")
        a, b = (SLIDE.normalize_doc({"storyboard": cards}) for cards in (old, new))
        got, _applied, failures = SLIDE.apply(a, SLIDE.diff(a, b))
        assert got == b and not failures


@pytest.mark.asyncio
async def test_board_without_diff_asks_instead_of_replacing_with_a_stale_copy(tmp_path):
    def build(environ):
        app = App(GRAPH_ROOT, environ=environ)
        app.whiteboard(**{**GRAPH_KWARGS, "diff": None})
        return app

    async with _open(build, tmp_path, ".json") as d:
        await d.edit(node("a"), by="agent")
        stale = d.copy()
        await d.edit(label("a", "人が直した"))
        await d.outside(rewrite(d.copy(), add_node("c")))
        assert set(labels(d.doc)) == {"a", "c"}
        await d.outside(rewrite(stale, add_node("e")))
        assert labels(d.doc)["a"] == "人が直した" and d.app.home.halted == "replace_pending"


@pytest.mark.asyncio
async def test_failing_diff_asks_instead_of_replacing_what_the_person_changed(tmp_path):
    def build(environ):
        app = App(GRAPH_ROOT, environ=environ)
        app.whiteboard(**{**GRAPH_KWARGS, "diff": lambda old, new: 1 / 0})
        return app

    async with _open(build, tmp_path, ".json") as d:
        await d.edit(node("a"), by="agent")
        await d.outside(rewrite(d.copy(), add_node("c")))
        assert set(labels(d.doc)) == {"a", "c"}  # nobody else's work is at stake
        await d.edit(label("a", "人が直した"))
        await d.outside(rewrite(d.copy(), set_label("a", "別の案")))
        assert labels(d.doc)["a"] == "人が直した" and d.app.home.halted == "replace_pending"
