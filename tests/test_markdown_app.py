"""Unit tests for comp_sdk.markdown_app: the export and sync shared by the Markdown companions."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from comp_sdk import ToolRefused
from comp_sdk import markdown_board as MB
from comp_sdk.markdown_app import MarkdownFiles, expertise_kwargs, op_json


class _Board:
    def __init__(self, text: str | None) -> None:
        self.applied: list[dict] = []
        self.doc = None if text is None else MB.from_text(text)

    def snapshot(self):
        return None if self.doc is None else SimpleNamespace(doc=self.doc, name="文書", revision=3)

    async def apply(self, ops, base, **kw):
        self.applied = ops
        return SimpleNamespace(applied=ops, to_json=lambda: {"ok": True, "revision": base + 1})


def _files(tmp_path, text: str | None = "# 題\n\n本文。\n", **kw) -> tuple[MarkdownFiles, _Board]:
    board = _Board(text)
    manifest = SimpleNamespace(tool_prefix="comp_demo")
    app = SimpleNamespace(board=board, home=None, data_dir=tmp_path / "data", manifest=manifest)
    return MarkdownFiles(app, **{"max_bytes": 1024 * 1024, **kw}), board


def test_export_adds_the_suffix_and_encodes(tmp_path):
    files, _ = _files(tmp_path, encode=str.upper, text="abc")
    res = asyncio.run(files.export(str(tmp_path / "out")))
    assert res["ok"] is True and res["file_name"] == "out.md" and res["size"] == 3
    assert (tmp_path / "out.md").read_text(encoding="utf-8") == "ABC"


def test_export_without_path_uses_the_document_name(tmp_path):
    files, _ = _files(tmp_path)
    assert asyncio.run(files.export())["file_path"] == str(tmp_path / "data" / "exports" / "文書.md")


def test_export_refuses_bad_targets_and_leaves_nothing(tmp_path):
    files, _ = _files(tmp_path)
    (tmp_path / "dir.md").mkdir()
    for bad in ("relative.md", str(tmp_path / "a\x00b.md"), str(tmp_path / "dir.md")):
        with pytest.raises(ToolRefused):
            asyncio.run(files.export(bad))
    small, _ = _files(tmp_path, max_bytes=2)
    with pytest.raises(ToolRefused):
        asyncio.run(small.export(str(tmp_path / "big.md")))
    assert [p.name for p in tmp_path.glob("*.md*")] == ["dir.md"]


def test_no_open_document_names_the_docs_tool_of_the_app(tmp_path):
    files, _ = _files(tmp_path, text=None)
    with pytest.raises(ToolRefused, match="comp_demo_docs"):
        asyncio.run(files.export())


def test_sync_applies_only_the_difference_after_decoding(tmp_path):
    seen = []
    files, board = _files(tmp_path, decode=lambda raw, src: seen.append(src) or raw.replace(b"OLD", "直した本文。".encode()))
    src = tmp_path / "ext.md"
    src.write_text("# 題\n\nOLD\n", encoding="utf-8", newline="\n")
    res = asyncio.run(files.sync(f'"{src}"'))
    assert res["changed"] is True and res["source_path"] == str(src.resolve()) and seen == [src]
    assert [(op["action"], op["text"]) for op in board.applied] == [("replace", "直した本文。")]


def test_sync_of_the_same_text_changes_nothing(tmp_path):
    files, board = _files(tmp_path)
    src = tmp_path / "same.md"
    src.write_text("# 題\n\n本文。\n", encoding="utf-8", newline="\n")
    assert asyncio.run(files.sync(str(src)))["changed"] is False and board.applied == []


def test_expertise_kwargs_put_the_notes_after_the_op_reference():
    kw = expertise_kwargs("comp_demo_app", name="専門家", system="役。", ops_notes="### 補足\n" + op_json({"text": "字"}))
    assert kw["ops_doc"].startswith(MB.OPS_DOC.rstrip("\n")) and kw["ops_doc"].endswith('\n\n### 補足\n{"text": "字"}')
    assert kw["knowledge_dir"] == "comp_demo_app/expertise"
