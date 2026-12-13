"""End-to-end integration tests for comp-write: stdio MCP + Markdown paragraph diff + images + portable .assets + Dual-Lane sync + GUI."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import sys
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image


def _extract_csrf_token(html: str) -> str:
    m = re.search(r'<meta\s+name="comp-csrf-token"\s+content="([^"]+)"', html)
    assert m, f"CSRF meta tag not found in HTML head:\n{html[:600]}"
    return m.group(1)


def _extract_asset_urls(html: str) -> list[str]:
    urls: list[str] = []
    for pat in (r'<link[^>]+href="([^"]+)"', r'<script[^>]+src="([^"]+)"'):
        for m in re.finditer(pat, html):
            u = m.group(1)
            if u.startswith("/"):
                urls.append(u)
    return urls


def _parse_mcp_result(call_res) -> dict:
    is_err = getattr(call_res, "is_error", getattr(call_res, "isError", False))
    assert not is_err, f"MCP tool returned error: {call_res.content}"
    assert call_res.content, "Empty MCP tool content"
    return json.loads(call_res.content[0].text)


def _find_instance_info(comp_home: Path) -> dict:
    infos = list(comp_home.rglob("instance.json"))
    assert infos, f"No instance.json found under {comp_home}"
    return json.loads(infos[0].read_text(encoding="utf-8"))


def _make_png_b64(w: int = 32, h: int = 24) -> str:
    img = Image.new("RGB", (w, h), (37, 99, 235))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


@pytest.mark.asyncio
async def test_comp_write_stdio_mcp_markdown_images_sync_and_gui_e2e(tmp_path):
    comp_home = tmp_path / "comp_home"
    workspace = tmp_path / "write_ws"
    comp_home.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["COMP_APP_HOME"] = str(comp_home)
    env["COMP_APP_UI"] = "headless"

    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_write_app", "--workspace", str(workspace), "--ui", "headless"],
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Verify exactly 8 MCP tools exposed (no human_tool leaked)
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected_tools = {
                "comp_write_docs",
                "comp_write_read",
                "comp_write_write",
                "comp_write_reply",
                "comp_write_listen",
                "comp_write_materials",
                "comp_write_images",
                "comp_write_export",
            }
            assert tool_names == expected_tools

            # 2. Create a new Markdown document
            res_new = _parse_mcp_result(
                await session.call_tool("comp_write_docs", {"action": "new", "name": "設計提案書"})
            )
            assert res_new["ok"] is True
            rev0 = res_new["doc"]["revision"]

            # 3. Upload an image via comp_write_images(action="add") and verify list/get
            res_img = _parse_mcp_result(
                await session.call_tool(
                    "comp_write_images",
                    {
                        "action": "add",
                        "data": _make_png_b64(64, 48),
                        "mime_type": "image/png",
                        "filename": "arch.png",
                    },
                )
            )
            assert res_img["ok"] is True
            img_name = res_img["image"].get("filename") or res_img["image"].get("name")
            img_url = res_img["image"]["url"]
            assert img_url == f"/api/images/{img_name}"

            res_img_list = _parse_mcp_result(
                await session.call_tool("comp_write_images", {"action": "list"})
            )
            assert any((i.get("filename") or i.get("name")) == img_name for i in res_img_list["images"])

            # 4. Write paragraphs (insert + image reference) and perform surgical find-replace
            res_w1 = _parse_mcp_result(
                await session.call_tool(
                    "comp_write_write",
                    {
                        "base_revision": rev0,
                        "ops": [
                            {
                                "action": "insert",
                                "text": f"# 設計提案書\n\n本ドキュメントは仮案です。\n\n![構成図]({img_url})",
                            }
                        ],
                        "reply": "初稿と構成図を挿入しました。",
                    },
                )
            )
            assert res_w1["ok"] is True
            rev1 = res_w1["revision"]

            # Read board to find paragraph id containing "仮案"
            rd1 = _parse_mcp_result(await session.call_tool("comp_write_read", {}))
            bv = str(rd1.get("board_view") or rd1)
            assert "本ドキュメントは仮案です。" in bv
            target_pid = ""
            for line in bv.splitlines():
                if "本ドキュメントは仮案です。" in line:
                    m_pid = re.search(r"\b(p\d+)\b", line)
                    if m_pid:
                        target_pid = m_pid.group(1)
                        break
            assert target_pid, f"Paragraph id not found in board_view:\n{bv}"

            res_w2 = _parse_mcp_result(
                await session.call_tool(
                    "comp_write_write",
                    {
                        "base_revision": rev1,
                        "ops": [
                            {
                                "action": "replace",
                                "id": target_pid,
                                "find": "仮案",
                                "text": "確定版",
                            }
                        ],
                        "reply": "仮案を確定版へ推敲しました。",
                    },
                )
            )
            assert res_w2["ok"] is True

            # Wait briefly for autosave debounce and verify portable .assets/ on disk
            await asyncio.sleep(0.5)
            saved_md = workspace / "設計提案書.md"
            assert saved_md.is_file()
            saved_text = saved_md.read_text(encoding="utf-8")
            assert "確定版" in saved_text
            assert ".assets/" in saved_text
            assert (workspace / "設計提案書.assets" / img_name).is_file()

            # 5. Export self-contained Markdown with base64 embedded image
            embedded_out = workspace / "embedded_export.md"
            res_exp = _parse_mcp_result(
                await session.call_tool(
                    "comp_write_export",
                    {"action": "export", "path": str(embedded_out)},
                )
            )
            assert res_exp["ok"] is True
            assert embedded_out.is_file()
            exp_text = embedded_out.read_text(encoding="utf-8")
            assert "data:image/png;base64," in exp_text

            # 6. Dual-Lane sync: parent writes external .md directly and calls action="sync"
            ext_md = workspace / "free_draft.md"
            ext_md.write_text("# 自由執筆タイトル\n\n親エージェントが直接書いた段落です。\n", encoding="utf-8")
            res_sync = _parse_mcp_result(
                await session.call_tool(
                    "comp_write_export",
                    {"action": "sync", "source_path": str(ext_md)},
                )
            )
            assert res_sync["ok"] is True
            rd_sync = _parse_mcp_result(await session.call_tool("comp_write_read", {}))
            assert "自由執筆タイトル" in str(rd_sync)

            # 7. Verify GUI HTTP server, all assets, human tools, and live comp_write_listen wakeup
            info = _find_instance_info(comp_home)
            gui_url = info["gui_url"].rstrip("/")
            async with httpx.AsyncClient() as gui:
                page_resp = await gui.get(f"{gui_url}/")
                assert page_resp.status_code == 200
                csrf = _extract_csrf_token(page_resp.text)
                headers = {"X-Comp-Token": csrf, "Origin": gui_url}

                for asset_url in _extract_asset_urls(page_resp.text):
                    a_resp = await gui.get(f"{gui_url}{asset_url}")
                    assert a_resp.status_code == 200, f"Asset failed: {asset_url} -> {a_resp.status_code}"

                st_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_write_settings",
                    headers=headers,
                    json={"image_max_edge": 1200},
                )
                assert st_resp.status_code == 200
                assert st_resp.json()["result"]["image_max_edge"] == 1200

                gui_exp = workspace / "gui_export.md"
                ex_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_write_export_dialog",
                    headers=headers,
                    json={"path": str(gui_exp)},
                )
                assert ex_resp.status_code == 200 and gui_exp.is_file()

                # Live listen wakeup from GUI chat
                listen_task = asyncio.create_task(
                    session.call_tool("comp_write_listen", {"timeout_sec": 10})
                )
                await asyncio.sleep(0.3)
                say_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_write_say",
                    headers=headers,
                    json={"text": "第2段落をもう少し簡潔にして"},
                )
                assert say_resp.status_code == 200

                listen_res = _parse_mcp_result(await listen_task)
                assert listen_res["ok"] is True
                assert listen_res["event"] == "human_message"
                assert "第2段落" in str(listen_res["requests"])
