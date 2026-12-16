"""The public `comp_sdk` surface the companions build on, driven through a real stdio MCP process and its GUI."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import sys
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import comp_sdk
from comp_sdk import App, DefinitionError, ExpertiseSpec
from comp_sdk import markdown_board as MB

APP_PY = '''
import logging
from pathlib import Path
from typing import Any

from comp_sdk import App, ToolImage
from comp_sdk import markdown_board as MB

logger = logging.getLogger(__name__)


def build_app(environ=None, root=None):
    app = App(root or Path(__file__).resolve().parent.parent, environ=environ)
    app.gui("web")
    app.whiteboard(first_doc="最初の文書", **MB.whiteboard_kwargs(format="comp-first/1", scratchpad="docs"))
    app.expertise(name="demo", system="役割の文", knowledge_dir="comp_first_app/expertise")
    app.serve_data("files", app.data_dir / "files")

    @app.on_start
    def started():
        logger.info("STARTED")

    @app.on_first_use
    async def first_use():
        snap = app.board.snapshot()
        logger.info("FIRST_USE %s", snap.name if snap else "none")

    @app.tool
    def comp_first_info() -> dict:
        """Report the public settings."""
        return {"ui_mode": app.ui_mode, "flag": app.environ.get("COMP_FIRST_FLAG"),
                "url": app.data_url("files", "a b/図#1.png", version=7)}

    @app.tool
    def comp_first_picture(found: bool = True) -> dict[str, Any] | ToolImage:
        """Return a picture."""
        return ToolImage(b"png-bytes", "image/png", {"name": "図"}) if found else {"ok": False}

    return app


if __name__ == "__main__":
    build_app().run()
'''
FIRST = "最初の文書"


@pytest.fixture
def app_root(tmp_path) -> Path:
    root = tmp_path / "comp-first"
    files = {
        "comp_app.json": json.dumps({
            "format": "comp-app/1", "id": "comp-first", "tool_prefix": "comp_first", "label": "first",
            "version": "0.1.0", "entry": "comp_first_app",
            "ui": {"kit": ["scribe"], "scribe": {"layout": "document"}},
        }),
        "comp_first_app/__init__.py": "",
        "comp_first_app/app.py": APP_PY,
        "comp_first_app/__main__.py": "from .app import build_app\n\nbuild_app().run()\n",
        "comp_first_app/expertise/rules/10-b.md": "# 二つ目\n\n- 後の作法\n",
        "comp_first_app/expertise/rules/00-a.md": "# 一つ目\n\n- 先の作法\n",
        "web/index.html": "<!DOCTYPE html>\n<html><head></head><body></body></html>\n",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


class Running:
    def __init__(self, session: ClientSession, home: Path, folder: Path) -> None:
        self.session, self.home, self.folder = session, home, folder

    async def ai(self, tool: str, **args):
        res = await self.session.call_tool(f"comp_first_{tool}", args)
        return json.loads(res.content[0].text)

    async def gui(self, tool: str, **args):
        info = json.loads(next(self.home.rglob("instance.json")).read_text(encoding="utf-8"))
        base = info["gui_url"].rstrip("/")
        async with httpx.AsyncClient() as client:
            page = (await client.get(f"{base}/")).text
            token = re.search(r'name="comp-csrf-token"\s+content="([^"]+)"', page).group(1)
            res = await client.post(f"{base}/api/tools/comp_first_{tool}", json=args, headers={"X-Comp-Token": token})
        return res.json()["result"]

    def docs(self) -> list[str]:
        return sorted(p.stem for p in self.folder.glob("*.md"))

    def log(self) -> list[str]:
        lines = next(self.home.rglob("app.jsonl")).read_text(encoding="utf-8").splitlines()
        return [r["message"] for r in map(json.loads, lines) if r["logger"] == "comp_first_app.app"]


@pytest.fixture(params=["workspace", "scratchpad"])
def mode(request) -> str:
    return request.param


@pytest.fixture
def launch(app_root, tmp_path, mode):
    """`async with launch() as app` starts the demo app over stdio; call it again for a second run."""
    home, work = tmp_path / "comp_home", tmp_path / "work"
    work.mkdir()
    folder = work if mode == "workspace" else home / "comp-first" / "data" / "docs"

    @contextlib.asynccontextmanager
    async def start():
        where = ["--workspace", str(work)] if mode == "workspace" else ["--scratchpad"]
        params = StdioServerParameters(
            command=sys.executable, args=["-P", "-m", "comp_first_app", "--ui", "headless", *where],
            env={**os.environ, "COMP_APP_HOME": str(home), "COMP_APP_UI": "window",
                 "COMP_FIRST_FLAG": "on", "PYTHONPATH": str(app_root)},
        )
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            yield Running(session, home, folder)

    start.folder = folder
    return start


@pytest.mark.asyncio
async def test_starting_and_looking_around_creates_no_document(launch):
    async with launch() as app:
        await app.session.list_tools()
        await app.session.read_resource("comp://comp-first/guide")
        assert (await app.ai("docs", action="list"))["docs"] == []
        assert app.log() == ["STARTED"]
    assert not list(launch.folder.glob("*"))


@pytest.mark.asyncio
async def test_first_document_appears_when_the_ai_uses_the_app(launch):
    async with launch() as app:
        assert (await app.ai("read"))["doc"]["name"] == FIRST
        assert app.docs() == [FIRST]
        await app.ai("read")
        assert app.log() == ["STARTED", f"FIRST_USE {FIRST}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [("docs", {"action": "list"}), ("read", {})])
async def test_first_document_appears_when_the_window_opens(launch, call):
    async with launch() as app:
        await app.gui(call[0], **call[1])
        assert (await app.ai("read"))["doc"]["name"] == FIRST
        assert app.docs() == [FIRST]


@pytest.mark.asyncio
async def test_document_the_ai_names_is_the_only_one(launch):
    async with launch() as app:
        assert (await app.ai("docs", action="open", name="無い文書"))["ok"] is False
        assert app.docs() == [] and app.log() == ["STARTED"]
        assert (await app.ai("docs", action="new", name="設計書"))["ok"] is True
        assert (await app.gui("read"))["doc"]["name"] == "設計書"
        assert app.docs() == ["設計書"]
        assert app.log() == ["STARTED", "FIRST_USE 設計書"]


@pytest.mark.asyncio
async def test_existing_documents_are_left_for_the_user_to_pick(launch):
    launch.folder.mkdir(parents=True, exist_ok=True)
    (launch.folder / "前からある.md").write_text("# 前からある\n", encoding="utf-8")
    async with launch() as app:
        assert (await app.ai("read"))["doc"] is None
        assert app.docs() == ["前からある"]
        assert app.log() == ["STARTED", "FIRST_USE none"]


@pytest.mark.asyncio
async def test_one_first_document_for_simultaneous_calls_from_two_hosts(launch):
    async with launch() as owner, launch() as second:
        results = await asyncio.gather(
            owner.ai("read"), second.ai("read"), owner.gui("read"), owner.gui("docs", action="list"), second.ai("info")
        )
        assert [r["doc"]["name"] for r in results[:3]] == [FIRST] * 3
        assert owner.docs() == [FIRST]
        assert owner.log().count(f"FIRST_USE {FIRST}") == 1


@pytest.mark.asyncio
async def test_deleted_first_document_does_not_come_back_in_the_same_run(launch):
    async with launch() as app:
        await app.ai("read")
        assert (await app.gui("docs", action="delete", name=FIRST)).get("ok") is True
        await app.ai("read")
        assert app.docs() == []


@pytest.mark.asyncio
async def test_settings_data_url_guide_and_module_log(launch):
    async with launch() as app:
        assert await app.ai("info") == {
            "ui_mode": "headless",  # --ui wins over COMP_APP_UI
            "flag": "on",
            "url": "/_sdk/data/files/a%20b/%E5%9B%B3%231.png?v=7",
        }
        target = app.home / "comp-first" / "data" / "files" / "a b" / "図#1.png"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"png")
        info = json.loads(next(app.home.rglob("instance.json")).read_text(encoding="utf-8"))
        async with httpx.AsyncClient() as client:
            url = info["gui_url"].rstrip("/") + (await app.ai("info"))["url"]
            assert (await client.get(url)).content == b"png"
        guide = (await app.session.read_resource("comp://comp-first/guide")).contents[0].text
        assert guide.index("役割の文") < guide.index("## ドメインのルール") < guide.index("先の作法") < guide.index("後の作法")


@pytest.mark.asyncio
async def test_a_picture_reaches_both_hosts_as_an_image_and_the_page_as_a_data_uri(launch):
    async with launch() as owner, launch() as relayed:
        for host in (owner, relayed):
            res = await host.session.call_tool("comp_first_picture", {})
            text, image = res.content
            assert json.loads(text.text) == {"name": "図", "mime": "image/png"}
            assert image.type == "image" and image.mime_type == "image/png" and base64.b64decode(image.data) == b"png-bytes"
            assert res.structured_content is None  # hosts would show it instead of the picture
            assert await host.ai("picture", found=False) == {"ok": False}
        uri = "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()
        assert await owner.gui("picture") == {"name": "図", "mime": "image/png", "data_uri": uri}


# ----------------------------------------------------------------------
# Without a process
# ----------------------------------------------------------------------
def test_public_names():
    for name in ("CHAT_KINDS", "Doc", "ExpertiseSpec", "Op", "OpFailure", "REPLACE_ACTION", "WILDCARD_KEY",
                 "ToolImage", "ToolRefused", "no_doc_message"):
        assert name in comp_sdk.__all__ and hasattr(comp_sdk, name)


def test_environ_is_what_the_app_was_built_with_and_read_only(app_root, tmp_path):
    app = App(app_root, environ={"COMP_APP_HOME": str(tmp_path / "h"), "X": "1"})
    assert app.environ["X"] == "1" and app.ui_mode == "auto"
    with pytest.raises(TypeError):
        app.environ["X"] = "2"


def test_panels_stay_open_unless_the_manifest_folds_them(app_root):
    assert App(app_root).manifest.ui["scribe"] == {"layout": "document", "panels": "open"}
    path = app_root / "comp_app.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))

    def use(scribe: dict) -> App:
        path.write_text(json.dumps({**manifest, "ui": {"kit": ["scribe"], "scribe": scribe}}), encoding="utf-8")
        return App(app_root)

    assert use({"layout": "document", "panels": "folded"}).manifest.ui["scribe"]["panels"] == "folded"
    for bad in ({"layout": "document", "panels": "hidden"}, {"layout": "canvas", "panels": "folded"}):
        with pytest.raises(DefinitionError):
            use(bad)


def test_data_url_needs_a_registered_folder(app_root, tmp_path):
    app = App(app_root, environ={"COMP_APP_HOME": str(tmp_path / "h")})
    with pytest.raises(DefinitionError):
        app.data_url("nothing", "a.png")
    app.serve_data("files", tmp_path)
    assert app.data_url("files", "a.png") == "/_sdk/data/files/a.png"


def test_rule_already_in_the_system_text_is_not_repeated(app_root):
    rule = (app_root / "comp_first_app/expertise/rules/00-a.md").read_text(encoding="utf-8")
    spec = ExpertiseSpec(name="x", system=f"前置き\n{rule}", knowledge_dir="comp_first_app/expertise")
    text = "\n".join(spec.guide_sections(app_root))
    assert text.count("先の作法") == 1 and text.count("後の作法") == 1


@pytest.mark.asyncio
async def test_first_document_avoids_a_name_taken_by_another_format(app_root, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / f"{FIRST}.json").write_text('{"someone": "else"}', encoding="utf-8")
    app = App(app_root, environ={"COMP_APP_HOME": str(tmp_path / "h"), "COMP_APP_WORKSPACE": str(work)})
    kwargs = MB.whiteboard_kwargs(format="comp-first/1", scratchpad="docs")
    app.whiteboard(**{**kwargs, "suffix": ".json", "sniff": lambda doc: False})
    await app.home.start()
    try:
        snap = await app.home.ensure_first_doc(FIRST)
        assert snap is not None and snap.name != FIRST
        assert (work / f"{FIRST}.json").read_text(encoding="utf-8") == '{"someone": "else"}'
    finally:
        await app.home.stop()
