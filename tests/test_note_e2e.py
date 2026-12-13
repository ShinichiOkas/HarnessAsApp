"""End-to-end integration tests for comp-note: stdio MCP + local SQLite RAG + folder tree + exclude filter + citations + Dual-Lane sync + GUI."""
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


@pytest.mark.asyncio
async def test_comp_note_stdio_mcp_rag_search_exclude_and_gui_e2e(tmp_path):
    comp_home = tmp_path / "comp_home"
    workspace = tmp_path / "note_ws"
    kb_dir = tmp_path / "knowledge_docs"
    comp_home.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    kb_dir.mkdir(parents=True, exist_ok=True)

    # Prepare sample local knowledge base files
    (kb_dir / "policy.md").write_text(
        "# 来期運用ポリシー\n\n予算上限は 3000 万円とし、四半期ごとにレビューを実施する。\n\n## セキュリティ\n外部 CDN の利用は禁止し、完全オフライン運用を徹底する。\n",
        encoding="utf-8",
    )
    (kb_dir / "roadmap.md").write_text(
        "# 開発ロードマップ\n\nフェーズ 1 ではローカル RAG エンジンとフォルダツリーを構築する。\nフェーズ 2 で引用付きレポート自動生成を拡張する。\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["COMP_APP_HOME"] = str(comp_home)
    env["COMP_APP_UI"] = "headless"

    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_note_app", "--workspace", str(workspace), "--ui", "headless"],
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Verify exactly 8 MCP tools exposed (no human_tool leaked)
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected_tools = {
                "comp_note_docs",
                "comp_note_read",
                "comp_note_write",
                "comp_note_reply",
                "comp_note_listen",
                "comp_note_materials",
                "comp_note_sources",
                "comp_note_export",
            }
            assert tool_names == expected_tools

            # 2. Create a new note document
            res_new = _parse_mcp_result(
                await session.call_tool("comp_note_docs", {"action": "new", "name": "調査レポート"})
            )
            assert res_new["ok"] is True
            rev0 = res_new["doc"]["revision"]

            # 3. Register local folder -> auto RAG index
            res_add = _parse_mcp_result(
                await session.call_tool(
                    "comp_note_sources",
                    {"action": "add", "path": str(kb_dir)},
                )
            )
            assert res_add["ok"] is True

            res_list = _parse_mcp_result(
                await session.call_tool("comp_note_sources", {"action": "list"})
            )
            assert res_list["ok"] is True
            assert len(res_list["folders"]) >= 1
            assert res_list["folders"][0]["indexed"] >= 2

            # Verify folder files listing includes index_status
            res_files = _parse_mcp_result(
                await session.call_tool(
                    "comp_note_sources",
                    {"action": "files", "path": str(kb_dir)},
                )
            )
            assert res_files["ok"] is True
            entries = res_files["entries"]
            assert any(e["name"] == "policy.md" and e.get("index_status") == "indexed" for e in entries)

            # 4. Run Japanese BM25 RAG search & verify citation format
            res_search = _parse_mcp_result(
                await session.call_tool(
                    "comp_note_sources",
                    {"action": "search", "query": "予算上限 3000 万円 オフライン", "top_k": 5},
                )
            )
            assert res_search["ok"] is True
            assert res_search["total_hits"] >= 1
            top_hit = res_search["hits"][0]
            assert top_hit["file"] == "policy.md"
            assert top_hit["citation"].startswith("[source: policy.md#")

            # 5. Write cited summary onto the Markdown whiteboard
            cite = top_hit["citation"]
            res_w = _parse_mcp_result(
                await session.call_tool(
                    "comp_note_write",
                    {
                        "base_revision": rev0,
                        "ops": [
                            {
                                "action": "insert",
                                "text": f"# 調査レポート\n\n来期の予算上限は 3000 万円で、完全オフライン運用を徹底する。{cite}",
                            }
                        ],
                        "reply": f"資料から予算とセキュリティ方針をまとめました。{cite}",
                    },
                )
            )
            assert res_w["ok"] is True

            # 6. Export Markdown & check modes reference
            exp_path = workspace / "report_out.md"
            res_exp = _parse_mcp_result(
                await session.call_tool(
                    "comp_note_export",
                    {"action": "export", "path": str(exp_path)},
                )
            )
            assert res_exp["ok"] is True
            assert exp_path.is_file()
            assert "3000 万円" in exp_path.read_text(encoding="utf-8")

            res_modes = _parse_mcp_result(
                await session.call_tool("comp_note_export", {"action": "modes"})
            )
            assert res_modes["ok"] is True
            assert set(res_modes["modes"].keys()) >= {"qa", "summary", "report", "edit", "faq"}

            # 7. Dual-Lane sync from external .md
            ext_md = workspace / "free_report.md"
            ext_md.write_text("# 自由執筆レポート\n\n親エージェントが直接生成した本文です。\n", encoding="utf-8")
            res_sync = _parse_mcp_result(
                await session.call_tool(
                    "comp_note_export",
                    {"action": "sync", "source_path": str(ext_md)},
                )
            )
            assert res_sync["ok"] is True
            rd_sync = _parse_mcp_result(await session.call_tool("comp_note_read", {}))
            assert "自由執筆レポート" in str(rd_sync)

            # 8. Verify GUI HTTP server, all assets, exclude filter, export dialog, and live listen wakeup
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

                # Exclude policy.md via GUI tool -> search must no longer return policy.md
                ex_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_note_exclude",
                    headers=headers,
                    json={"action": "exclude", "folder": str(kb_dir), "rel": "policy.md"},
                )
                assert ex_resp.status_code == 200

                res_search_after = _parse_mcp_result(
                    await session.call_tool(
                        "comp_note_sources",
                        {"action": "search", "query": "予算上限 3000 万円", "top_k": 5},
                    )
                )
                assert all(h["file"] != "policy.md" for h in res_search_after["hits"])

                # GUI export dialog
                gui_exp = workspace / "gui_note_out.md"
                ge_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_note_export_dialog",
                    headers=headers,
                    json={"path": str(gui_exp)},
                )
                assert ge_resp.status_code == 200 and gui_exp.is_file()

                # Live listen wakeup from GUI chat
                listen_task = asyncio.create_task(
                    session.call_tool("comp_note_listen", {"timeout_sec": 10})
                )
                await asyncio.sleep(0.3)
                say_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_note_say",
                    headers=headers,
                    json={"text": "[モード: FAQ] ロードマップから FAQ を作成してください"},
                )
                assert say_resp.status_code == 200

                listen_res = _parse_mcp_result(await listen_task)
                assert listen_res["ok"] is True
                assert listen_res["event"] == "human_message"
                assert "FAQ" in str(listen_res["requests"])
