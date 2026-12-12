"""End-to-end integration tests for comp-sheet: stdio MCP + Excel table ops + Host-AI row-batch processing."""
from __future__ import annotations

import asyncio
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


def _extract_csrf_token(html: str) -> str:
    m = re.search(r'<meta\s+name="comp-csrf-token"\s+content="([^"]+)"', html)
    assert m, f"CSRF meta tag not found in HTML head:\n{html[:600]}"
    return m.group(1)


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
async def test_comp_sheet_stdio_mcp_table_ops_and_row_batch_e2e(tmp_path):
    comp_home = tmp_path / "comp_home"
    workspace = tmp_path / "sheet_ws"
    comp_home.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["COMP_APP_HOME"] = str(comp_home)
    env["COMP_APP_UI"] = "headless"

    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_sheet_app", "--workspace", str(workspace), "--ui", "headless"],
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Verify exactly 8 MCP tools exposed (no human_tool leaked)
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected_tools = {
                "comp_sheet_docs",
                "comp_sheet_read",
                "comp_sheet_write",
                "comp_sheet_reply",
                "comp_sheet_listen",
                "comp_sheet_materials",
                "comp_sheet_table",
                "comp_sheet_batch",
            }
            assert tool_names == expected_tools

            # 2. Ensure a process document is open
            res_new = _parse_mcp_result(
                await session.call_tool("comp_sheet_docs", {"action": "new", "name": "案件分類"})
            )
            assert res_new["ok"] is True
            rev0 = res_new["doc"]["revision"]

            # 3. Create an Excel table via comp_sheet_table(action="edit") with create_table + add_column
            res_create = _parse_mcp_result(
                await session.call_tool(
                    "comp_sheet_table",
                    {
                        "action": "edit",
                        "ops": [
                            {
                                "op": "create_table",
                                "sheet": "案件一覧",
                                "columns": ["ID", "案件名", "概要", "分類", "理由"],
                                "rows": [
                                    ["P1", "AI検索導入", "社内規程のRAG検索システム構築", "", ""],
                                    ["P2", "スタジアム配信", "プロ野球の低遅延ライブ映像配信", "", ""],
                                    ["P3", "基幹DB移行", "レガシーOracleからPostgreSQLへの刷新", "", ""],
                                ],
                            }
                        ],
                    },
                )
            )
            assert res_create["ok"] is True
            book_path = Path(res_create["book"])
            assert book_path.is_file() and book_path.suffix == ".xlsx"

            # 4. Aggregate / sort into a derived sheet & export CSV
            res_read_tbl = _parse_mcp_result(
                await session.call_tool("comp_sheet_table", {"action": "read", "sheet": "案件一覧"})
            )
            assert res_read_tbl["ok"] is True
            assert (res_read_tbl["rows"] if isinstance(res_read_tbl["rows"], int) else len(res_read_tbl["rows"])) >= 3

            res_csv = _parse_mcp_result(
                await session.call_tool("comp_sheet_table", {"action": "export_csv", "sheet": "案件一覧"})
            )
            assert res_csv["ok"] is True
            csv_path = Path(res_csv["path"])
            assert csv_path.is_file() and "AI検索導入" in csv_path.read_text(encoding="utf-8-sig")

            # 5. Configure row-processing board fields (instruction, read_cols, write_cols)
            rd = _parse_mcp_result(await session.call_tool("comp_sheet_read", {}))
            cur_rev = rd["doc"]["revision"]
            w_plan = _parse_mcp_result(
                await session.call_tool(
                    "comp_sheet_write",
                    {
                        "base_revision": cur_rev,
                        "ops": [
                            {"action": "set", "key": "instruction", "value": "B列（案件名）とC列（概要）からD列（分類）とE列（理由）を埋める"},
                            {"action": "set", "key": "read_cols", "value": ["B", "C"]},
                            {"action": "set", "key": "write_cols", "value": ["D", "E"]},
                        ],
                        "reply": "案件分類の指示と読み書き列を設定しました。",
                    },
                )
            )
            assert w_plan["ok"] is True

            # 6. Connect simulated Human GUI to trigger "all" row batch and verify listen wakes up!
            info = _find_instance_info(comp_home)
            gui_url = info["gui_url"].rstrip("/")
            async with httpx.AsyncClient() as gui:
                page_resp = await gui.get(f"{gui_url}/")
                assert page_resp.status_code == 200
                csrf = _extract_csrf_token(page_resp.text)
                headers = {"X-Comp-Token": csrf, "Origin": gui_url}

                # Human manually edits cell D4 first (should be protected from batch overwrite!)
                edit_resp = (
                    await gui.post(
                        f"{gui_url}/api/tools/comp_sheet_edit_cell",
                        json={"addr": "D4", "value": "インフラ（手動）"},
                        headers=headers,
                    )
                ).json()
                assert edit_resp["ok"] is True

                # Start comp_sheet_listen in background on MCP side
                listen_task = asyncio.create_task(
                    session.call_tool("comp_sheet_listen", {"timeout": 15.0})
                )
                await asyncio.sleep(0.2)

                # Human clicks "▶▶ 全件を流してブックに書く" in GUI
                run_resp = (
                    await gui.post(
                        f"{gui_url}/api/tools/comp_sheet_run",
                        json={"mode": "all", "rows": [2, 3, 4], "on_filled": "skip"},
                        headers=headers,
                    )
                ).json()
                assert run_resp["ok"] is True

                # Listen wakes up immediately with batch start notification!
                ev = _parse_mcp_result(await asyncio.wait_for(listen_task, timeout=5.0))
                assert ev["ok"] is True
                assert ev["event"] == "human_message"

                # Agent fetches next chunk of rows
                nxt = _parse_mcp_result(
                    await session.call_tool("comp_sheet_batch", {"action": "next", "limit": 10})
                )
                assert nxt["ok"] is True
                assert len(nxt["rows"]) >= 2

                # Agent submits processed results for all rows in the chunk
                submitted = {
                    "2": {"D": "AI・RAG", "E": "社内規程のRAG検索システム構築のため"},
                    "3": {"D": "スポーツ配信", "E": "プロ野球の低遅延ライブ映像配信のため"},
                    "4": {"D": "DB刷新", "E": "OracleからPostgreSQL移行のため"},
                }
                sub = _parse_mcp_result(
                    await session.call_tool(
                        "comp_sheet_batch",
                        {"action": "submit", "results": submitted},
                    )
                )
                assert sub["ok"] is True
                assert sub["finished"] is True

            # 7. Verify actual .xlsx workbook on disk has AI results AND preserved human edit D4!
            wb = openpyxl.load_workbook(book_path, data_only=True)
            ws = wb["案件一覧"]
            assert ws["D2"].value == "AI・RAG"
            assert ws["E2"].value == "社内規程のRAG検索システム構築のため"
            assert ws["D3"].value == "スポーツ配信"
            assert ws["D4"].value == "インフラ（手動）"  # Protected human edit!
            wb.close()
