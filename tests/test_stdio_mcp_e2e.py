"""End-to-end integration tests: real stdio MCP subprocess + GUI HTTP co-editing + Single-Owner IPC."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _extract_csrf_token(html: str) -> str:
    m = re.search(r'<meta\s+name="comp-csrf-token"\s+content="([^"]+)"', html)
    assert m, f"CSRF meta tag not found in HTML head:\n{html[:600]}"
    return m.group(1)


def _parse_mcp_result(call_res) -> dict:
    is_err = getattr(call_res, "is_error", getattr(call_res, "isError", False))
    assert not is_err, f"MCP tool returned error: {call_res.content}"
    assert call_res.content, "Empty MCP tool content"
    text = call_res.content[0].text
    return json.loads(text)


def _find_instance_info(comp_home: Path) -> dict:
    infos = list(comp_home.rglob("instance.json"))
    assert infos, f"No instance.json found under {comp_home}"
    return json.loads(infos[0].read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_stdio_mcp_and_gui_coediting_and_listen_e2e(tmp_path):
    comp_home = tmp_path / "comp_home"
    workspace = tmp_path / "project_ws"
    comp_home.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["COMP_APP_HOME"] = str(comp_home)
    env["COMP_APP_UI"] = "headless"

    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_graph_app", "--workspace", str(workspace), "--ui", "headless"],
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Verify exposed MCP toolset (exactly 8 tools, no human-only tools leaked)
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected_tools = {
                "comp_graph_docs",
                "comp_graph_read",
                "comp_graph_write",
                "comp_graph_reply",
                "comp_graph_listen",
                "comp_graph_materials",
                "comp_graph_layout",
                "comp_graph_export_home",
            }
            assert tool_names == expected_tools

            # 2. Agent creates a new diagram in workspace
            res_new = _parse_mcp_result(
                await session.call_tool("comp_graph_docs", {"action": "new", "name": "arch"})
            )
            assert res_new["ok"] is True
            assert "guide" in res_new  # First-time onboarding domain guide
            rev0 = res_new["doc"]["revision"]

            # 3. Connect simulated Human GUI browser to the live GUI loopback URL
            info = _find_instance_info(comp_home)
            gui_url = info["gui_url"].rstrip("/")
            assert gui_url.startswith("http://127.0.0.1:")

            async with httpx.AsyncClient() as gui:
                # Health & HTML CSRF extraction
                h_resp = await gui.get(f"{gui_url}/_sdk/health")
                assert h_resp.status_code == 200
                page_resp = await gui.get(f"{gui_url}/")
                assert page_resp.status_code == 200
                csrf = _extract_csrf_token(page_resp.text)

                # Verify CSRF enforcement: call without token is rejected (403)
                bad_csrf = await gui.post(f"{gui_url}/api/tools/comp_graph_read", json={})
                assert bad_csrf.status_code == 403

                headers = {"X-Comp-Token": csrf, "Origin": gui_url}

                # 4. Agent adds 2 nodes & 1 edge + posts chat reply
                w_agent = _parse_mcp_result(
                    await session.call_tool(
                        "comp_graph_write",
                        {
                            "base_revision": rev0,
                            "ops": [
                                {"action": "add_node", "target_id": "n-ui", "label": "Frontend", "type": "boundary"},
                                {"action": "add_node", "target_id": "n-api", "label": "API", "type": "control"},
                                {"action": "add_edge", "target_id": "e-1", "source": "n-ui", "target": "n-api", "label": "HTTP"},
                            ],
                            "reply": "Frontend と API の初期構成を描きました。",
                        },
                    )
                )
                assert w_agent["ok"] is True
                rev1 = w_agent["revision"]
                assert rev1 > rev0

                # 5. Human reads from GUI and sees the nodes & AI chat message
                g_read1 = (await gui.post(f"{gui_url}/api/tools/comp_graph_read", json={"since_revision": -1}, headers=headers)).json()
                assert g_read1["ok"] is True
                g_res1 = g_read1["result"]
                assert g_res1["doc"]["revision"] == rev1
                assert len(g_res1["board"]["nodes"]) == 2
                assert any("初期構成を描きました" in c.get("text", "") for c in g_res1["chat"])

                # 6. Concurrent edits on DIFFERENT keys at the same base_revision=rev1 succeed!
                # Human adds a node n-db and selects it
                g_write = (
                    await gui.post(
                        f"{gui_url}/api/tools/comp_graph_write",
                        json={
                            "base_revision": rev1,
                            "ops": [{"action": "add_node", "target_id": "n-db", "label": "PostgreSQL", "type": "entity", "x": 600, "y": 200}],
                        },
                        headers=headers,
                    )
                ).json()
                assert g_write["ok"] is True and g_write["result"]["ok"] is True
                rev2 = g_write["result"]["revision"]

                # Human selects n-db in GUI
                await gui.post(
                    f"{gui_url}/api/tools/comp_graph_docs",
                    json={"action": "select", "selection": ["node:n-db"]},
                    headers=headers,
                )

                # Agent edits n-ui using OLD base_revision=rev1 -> touches("node:n-ui") != "node:n-db", so it COEXISTS!
                w_coexist = _parse_mcp_result(
                    await session.call_tool(
                        "comp_graph_write",
                        {
                            "base_revision": rev1,
                            "ops": [{"action": "update_node", "target_id": "n-ui", "label": "Web UI"}],
                        },
                    )
                )
                assert w_coexist["ok"] is True
                # And others_since automatically tells the Agent that Human modified the board!
                assert len(w_coexist["others_since"]["changes"]) >= 1
                rev3 = w_coexist["revision"]

                # Conflict test: editing n-ui again with stale base_revision=rev1 MUST be refused with code="stale"
                w_stale = _parse_mcp_result(
                    await session.call_tool(
                        "comp_graph_write",
                        {
                            "base_revision": rev1,
                            "ops": [{"action": "update_node", "target_id": "n-ui", "label": "Conflict"}],
                        },
                    )
                )
                assert w_stale["ok"] is False
                assert w_stale["code"] == "stale"

                # 7. Bidirectional GUI Chat via comp_graph_listen (Claude Code LLM replacement loop!)
                listen_task = asyncio.create_task(
                    session.call_tool("comp_graph_listen", {"timeout": 15.0})
                )
                # Give listen_task a brief moment to register as active listener
                for _ in range(30):
                    chk = (await gui.post(f"{gui_url}/api/tools/comp_graph_read", json={"since_revision": rev3}, headers=headers)).json()
                    if chk["result"]["agent"]["listening"]:
                        break
                    await asyncio.sleep(0.05)
                assert chk["result"]["agent"]["listening"] is True

                # Human types a request in GUI chat pane
                say_resp = (
                    await gui.post(
                        f"{gui_url}/api/tools/comp_graph_say",
                        json={"message": "選択中のDBへAPIから線を繋いで整列して"},
                        headers=headers,
                    )
                ).json()
                assert say_resp["ok"] is True and say_resp["result"]["ok"] is True

                # comp_graph_listen wakes up immediately with human message + GUI selection!
                listen_res = _parse_mcp_result(await asyncio.wait_for(listen_task, timeout=5.0))
                assert listen_res["ok"] is True
                assert listen_res["event"] == "human_message"
                assert "node:n-db" in listen_res["selection"]
                assert any("選択中のDB" in r.get("text", "") for r in listen_res["requests"])

                # Agent connects n-api -> n-db, runs auto-layout, and replies
                w_connect = _parse_mcp_result(
                    await session.call_tool(
                        "comp_graph_write",
                        {
                            "base_revision": listen_res["revision"],
                            "ops": [{"action": "add_edge", "target_id": "e-2", "source": "n-api", "target": "n-db", "label": "SQL"}],
                            "reply": "API から PostgreSQL へ接続しました。",
                        },
                    )
                )
                assert w_connect["ok"] is True

                res_layout = _parse_mcp_result(
                    await session.call_tool("comp_graph_layout", {"direction": "LR", "scope": "all"})
                )
                assert res_layout["ok"] is True

                # Export SVG to workspace/exports/arch.svg
                res_exp = _parse_mcp_result(
                    await session.call_tool("comp_graph_export_home", {"kind": "svg"})
                )
                assert res_exp["ok"] is True
                svg_path = Path(res_exp["path"])
                assert svg_path.is_file() and "<svg" in svg_path.read_text(encoding="utf-8")

            # 8. Single-Owner IPC Multiplexing: a SECOND stdio MCP session attaches to the SAME workspace!
            async with stdio_client(params) as (r2, w2):
                async with ClientSession(r2, w2) as session2:
                    await session2.initialize()
                    s2_read = _parse_mcp_result(await session2.call_tool("comp_graph_read", {}))
                    assert s2_read["ok"] is True
                    assert s2_read["doc"]["name"] == "arch"
                    assert "PostgreSQL" in s2_read["board_view"]
