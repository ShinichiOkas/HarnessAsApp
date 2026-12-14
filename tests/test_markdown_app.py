"""Unit tests for comp_sdk.markdown_app: the export and sync shared by the Markdown companions."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from comp_write_app.app import build_app as build_write

from comp_sdk import ToolRefused
from comp_sdk import markdown_board as MB
from comp_sdk.markdown_app import MarkdownFiles, expertise_kwargs, op_json


class _Board:
    def __init__(self, text: str | None) -> None:
        self.doc = None if text is None else MB.from_text(text)

    def snapshot(self):
        return None if self.doc is None else SimpleNamespace(doc=self.doc, name="文書", revision=3)


def _files(tmp_path, text: str | None = "# 題\n\n本文。\n", **kw) -> MarkdownFiles:
    board = _Board(text)
    manifest = SimpleNamespace(tool_prefix="comp_demo")
    app = SimpleNamespace(board=board, home=None, data_dir=tmp_path / "data", manifest=manifest)
    return MarkdownFiles(app, **{"max_bytes": 1024 * 1024, **kw})


def test_export_adds_the_suffix_and_encodes(tmp_path):
    files = _files(tmp_path, encode=str.upper, text="abc")
    res = asyncio.run(files.export(str(tmp_path / "out")))
    assert res["ok"] is True and res["file_name"] == "out.md" and res["size"] == 3
    assert (tmp_path / "out.md").read_text(encoding="utf-8") == "ABC"


def test_export_without_path_uses_the_document_name(tmp_path):
    files = _files(tmp_path)
    assert asyncio.run(files.export())["file_path"] == str(tmp_path / "data" / "exports" / "文書.md")


def test_export_refuses_bad_targets_and_leaves_nothing(tmp_path):
    files = _files(tmp_path)
    (tmp_path / "dir.md").mkdir()
    for bad in ("relative.md", str(tmp_path / "a\x00b.md"), str(tmp_path / "dir.md")):
        with pytest.raises(ToolRefused):
            asyncio.run(files.export(bad))
    small = _files(tmp_path, max_bytes=2)
    with pytest.raises(ToolRefused):
        asyncio.run(small.export(str(tmp_path / "big.md")))
    assert [p.name for p in tmp_path.glob("*.md*")] == ["dir.md"]


def test_no_open_document_names_the_docs_tool_of_the_app(tmp_path):
    files = _files(tmp_path, text=None)
    with pytest.raises(ToolRefused, match="comp_demo_docs"):
        asyncio.run(files.export())


async def _sync(tmp_path, text: str, **kw) -> tuple[dict, object]:
    """Sync a `.md` file holding `text` into a real app whose open document is "# 題 / 本文。"."""
    src = tmp_path / "ext.md"
    src.write_text(text, encoding="utf-8", newline="\n")
    app = build_write(environ={"COMP_APP_HOME": str(tmp_path / "home"), "COMP_APP_UI": "headless"})
    await app.whiteboard_instance.start()
    try:
        await app.home.new_doc("d", by="human")
        await app.board.apply([{"action": "insert", "text": "# 題\n\n本文。"}], app.board.revision, by="agent")
        res = await MarkdownFiles(app, max_bytes=1024, **kw).sync(f'"{src}"')
        return res, app.board.snapshot()
    finally:
        await app.whiteboard_instance.stop()


@pytest.mark.asyncio
async def test_sync_applies_only_the_difference_after_decoding(tmp_path):
    seen = []
    res, snap = await _sync(
        tmp_path,
        "# 題\n\nOLD",
        decode=lambda raw, src: seen.append(src) or raw.replace(b"OLD", "直した本文。".encode()),
    )
    assert res["changed"] is True and seen == [tmp_path / "ext.md"] and res["source_path"] == str(seen[0].resolve())
    assert res["applied"] == 1 and res["summary"] == "段落の差し替え 1"
    assert MB.text_of(snap.doc) == "# 題\n\n直した本文。"


@pytest.mark.asyncio
async def test_sync_of_the_same_text_changes_nothing(tmp_path):
    res, snap = await _sync(tmp_path, "# 題\n\n本文。")
    assert (res["ok"], res["changed"], res["summary"]) == (True, False, "変更なし") and res["revision"] == snap.revision


def test_expertise_kwargs_put_the_notes_after_the_op_reference():
    kw = expertise_kwargs("comp_demo_app", name="専門家", system="役。", ops_notes="### 補足\n" + op_json({"text": "字"}))
    assert kw["ops_doc"].startswith(MB.OPS_DOC.rstrip("\n")) and kw["ops_doc"].endswith('\n\n### 補足\n{"text": "字"}')
    assert kw["knowledge_dir"] == "comp_demo_app/expertise"
