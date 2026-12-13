"""End-to-end integration tests for comp-slide: stdio MCP + storyboard + PPTX ops + PNG preview + GUI listen."""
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
from pptx import Presentation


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
async def test_comp_slide_stdio_mcp_storyboard_pptx_preview_and_gui_e2e(tmp_path):
    comp_home = tmp_path / "comp_home"
    workspace = tmp_path / "slide_ws"
    comp_home.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["COMP_APP_HOME"] = str(comp_home)
    env["COMP_APP_UI"] = "headless"
    env["COMP_SLIDE_RENDERER"] = "pillow"

    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-m", "comp_slide_app", "--workspace", str(workspace), "--ui", "headless"],
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # 1. Verify exactly 8 MCP tools exposed (no human_tool leaked)
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected_tools = {
                "comp_slide_docs",
                "comp_slide_read",
                "comp_slide_write",
                "comp_slide_reply",
                "comp_slide_listen",
                "comp_slide_materials",
                "comp_slide_deck",
                "comp_slide_preview",
            }
            assert tool_names == expected_tools

            # 2. Verify help lists 30+ PPTX actions
            help_res = _parse_mcp_result(
                await session.call_tool("comp_slide_deck", {"action": "help"})
            )
            assert help_res["ok"] is True
            assert len(help_res["actions"]) >= 30
            assert "add_slide" in help_res["actions"]
            assert "add_chart" in help_res["actions"]
            assert "add_connector" in help_res["actions"]

            # 3. Create a new deck document
            res_new = _parse_mcp_result(
                await session.call_tool("comp_slide_docs", {"action": "new", "name": "製品紹介デッキ"})
            )
            assert res_new["ok"] is True
            rev0 = res_new["doc"]["revision"]

            # 4. Write storyboard via comp_slide_write
            res_sb = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_write",
                    {
                        "base_revision": rev0,
                        "ops": [
                            {"action": "sb_set", "goal": "技術リーダー向けに HarnessAsApp の価値を 3 分で伝える"},
                            {
                                "action": "sb_replace",
                                "slides": [
                                    {
                                        "sb_id": "sb1",
                                        "role": "cover",
                                        "title": "HarnessAsApp 製品紹介",
                                        "points": ["AI と人間が 1 つの GUI を共有する新世代 MCP スイート"],
                                        "visual": {"type": "diagram", "idea": "表紙ビジュアル"},
                                        "script": "本日は HarnessAsApp の全体像をご紹介します。",
                                    },
                                    {
                                        "sb_id": "sb2",
                                        "role": "body",
                                        "title": "3 つの設計原則",
                                        "points": [
                                            "1 コンパニオン 1 フォルダー + comp-sdk 共通基盤",
                                            "内部 LLM クライアントを持たない stdio MCP 設計",
                                            "完全オフライン UI とリアルタイム共同編集",
                                        ],
                                        "visual": {"type": "icon", "idea": "3 カラムカード"},
                                        "script": "設計の核となる 3 つの原則を説明します。",
                                    },
                                    {
                                        "sb_id": "sb3",
                                        "role": "wrapup",
                                        "title": "次のアクション",
                                        "points": ["comp-graph / comp-sheet / comp-slide を今すぐ試す"],
                                        "visual": {"type": "text", "idea": "まとめ"},
                                        "script": "ぜひお手元の環境でお試しください。",
                                    },
                                ],
                            },
                        ],
                        "reply": "3 枚のストーリーボードを作成しました。",
                    },
                )
            )
            assert res_sb["ok"] is True
            rd_sb = _parse_mcp_result(await session.call_tool("comp_slide_read", {}))
            assert "HarnessAsApp 製品紹介" in str(rd_sb)
            assert "3 つの設計原則" in str(rd_sb)

            # 5. Build real PPTX slides from storyboard
            res_build = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_deck",
                    {"action": "build_from_storyboard", "replace": True, "renderer": "pillow"},
                )
            )
            assert res_build["ok"] is True, res_build
            pptx_path = Path(res_build["pptx_path"])
            assert pptx_path.is_file()
            assert res_build["deck_summary"]["slide_count"] == 3

            # Verify PPTX on disk with python-pptx
            prs = Presentation(str(pptx_path))
            assert len(prs.slides) == 3
            s1_texts = [sh.text for sh in prs.slides[0].shapes if sh.has_text_frame]
            assert any("HarnessAsApp 製品紹介" in t for t in s1_texts)
            assert "全体像をご紹介します" in prs.slides[0].notes_slide.notes_text_frame.text

            # 6. Apply direct PPTX operations (add_shape + add_table + set_notes + replace_text)
            res_ops = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_deck",
                    {
                        "action": "operations",
                        "renderer": "pillow",
                        "operations": [
                            {
                                "action": "add_shape",
                                "slide_no": 2,
                                "kind": "rounded_rectangle",
                                "box": {"x": 65, "y": 24, "w": 28, "h": 18},
                                "fill": {"color": "#1E3A8A"},
                                "paragraphs": [{"text": "MCP 8ツール統一", "color": "#FFFFFF", "size": 16, "bold": True}],
                                "ref": "badge1",
                            },
                            {
                                "action": "add_table",
                                "slide_no": 3,
                                "box": {"x": 8, "y": 54, "w": 84, "h": 28},
                                "rows": [
                                    ["コンパニオン", "用途"],
                                    ["comp-graph", "連関図・構造図"],
                                    ["comp-sheet", "Excel表・バッチ処理"],
                                    ["comp-slide", "ストーリーボード・PPTX"],
                                ],
                            },
                            {
                                "action": "set_notes",
                                "slide_no": 3,
                                "text": "まとめスライドの台本を更新しました。",
                            },
                        ],
                    },
                )
            )
            assert res_ops["ok"] is True
            assert res_ops["result"]["applied_count"] == 3

            prs2 = Presentation(str(pptx_path))
            s2_texts = [sh.text for sh in prs2.slides[1].shapes if sh.has_text_frame]
            assert any("MCP 8ツール統一" in t for t in s2_texts)
            assert any(sh.has_table for sh in prs2.slides[2].shapes)
            assert "台本を更新しました" in prs2.slides[2].notes_slide.notes_text_frame.text

            # 7. Render previews & run quality inspection
            res_prev = _parse_mcp_result(
                await session.call_tool("comp_slide_preview", {"action": "render", "renderer": "pillow"})
            )
            assert res_prev["ok"] is True
            assert res_prev["renderer"] == "pillow"
            assert len(res_prev["images"]) == 3
            for img in res_prev["images"]:
                p = Path(img["path"])
                assert p.is_file()
                assert p.read_bytes()[:4] == b"\x89PNG"

            res_insp = _parse_mcp_result(
                await session.call_tool("comp_slide_preview", {"action": "inspect"})
            )
            assert res_insp["ok"] is True
            assert res_insp["quality"]["slide_count"] == 3

            # 8. Dual-Lane Free-Form Craft test: directly overwrite deck.pptx with python-pptx and call action="sync"
            free_prs = Presentation()
            free_prs.slide_width = prs2.slide_width
            free_prs.slide_height = prs2.slide_height
            free_sl = free_prs.slides.add_slide(free_prs.slide_layouts[6])
            tb = free_sl.shapes.add_textbox(914400, 914400, 9144000, 1828800)
            tb.text_frame.text = "自由制作レーンで直接生成したスライド"
            free_prs.save(str(pptx_path))

            res_sync = _parse_mcp_result(
                await session.call_tool("comp_slide_deck", {"action": "sync", "renderer": "pillow"})
            )
            assert res_sync["ok"] is True
            assert res_sync["slide_count"] == 1
            assert len(res_sync["images"]) == 1
            assert Path(res_sync["images"][0]["path"]).is_file()
            assert res_sync["quality"]["slide_count"] == 1

            # Restore 3-slide exported deck check via export_pptx
            export_path = workspace / "exported_deck.pptx"
            res_exp = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_deck",
                    {"action": "export_pptx", "output_path": str(export_path)},
                )
            )
            assert res_exp["ok"] is True
            assert export_path.is_file()
            assert len(Presentation(str(export_path)).slides) == 1

            # 8.5 Media pipeline E2E: glossary + script markup + voices + TTS (mock) + video (mock) + verify
            res_g_add = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_preview",
                    {
                        "action": "glossary",
                        "sub_action": "add",
                        "term": "MCP",
                        "reading": "エムシーピー",
                        "note": "Model Context Protocol",
                    },
                )
            )
            assert res_g_add["ok"] is True

            res_script_set = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_preview",
                    {
                        "action": "script",
                        "sub_action": "set",
                        "slide_no": 1,
                        "text": "こんにちは。[間0.5秒] **MCP** を使った {自由制作|じゆうせいさく} スライドです。",
                    },
                )
            )
            assert res_script_set["ok"] is True
            assert res_script_set["slides"][0]["issues"] == []
            assert "エムシーピー" in res_script_set["slides"][0]["plain_text"]
            assert "じゆうせいさく" in res_script_set["slides"][0]["plain_text"]

            res_voices = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_preview",
                    {"action": "voices", "voice": "ja-JP-NanamiNeural", "rate": 5, "pitch": 0},
                )
            )
            assert res_voices["ok"] is True
            assert res_voices["voice"]["voice"] == "ja-JP-NanamiNeural"

            res_tts = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_preview",
                    {"action": "tts", "backend": "mock"},
                )
            )
            assert res_tts["ok"] is True
            assert res_tts["synthesized"] == 1
            audio_url = res_tts["slides"][0]["audio_url"]
            assert audio_url.startswith("/_sdk/data/media/")

            # Second TTS call should hit cache
            res_tts2 = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_preview",
                    {"action": "tts", "backend": "mock"},
                )
            )
            assert res_tts2["ok"] is True
            assert res_tts2["cached"] == 1

            mp4_out = workspace / "demo_video.mp4"
            res_vid = _parse_mcp_result(
                await session.call_tool(
                    "comp_slide_preview",
                    {"action": "video", "backend": "mock", "output_path": str(mp4_out)},
                )
            )
            assert res_vid["ok"] is True
            assert mp4_out.is_file() and mp4_out.stat().st_size > 0
            assert res_vid["video_url"].startswith("/_sdk/data/media/")

            res_ver = _parse_mcp_result(
                await session.call_tool("comp_slide_preview", {"action": "verify"})
            )
            assert res_ver["ok"] is True
            assert res_ver["video"]["exists"] is True

            # 9. Verify GUI HTTP server, all assets, served preview PNG, served audio, and live comp_slide_listen wakeup
            info = _find_instance_info(comp_home)
            gui_url = info["gui_url"].rstrip("/")
            async with httpx.AsyncClient() as gui:
                page_resp = await gui.get(f"{gui_url}/")
                assert page_resp.status_code == 200
                csrf = _extract_csrf_token(page_resp.text)
                headers = {"X-Comp-Token": csrf, "Origin": gui_url}

                # All linked/injected assets return 200
                for asset_url in _extract_asset_urls(page_resp.text):
                    a_resp = await gui.get(f"{gui_url}{asset_url}")
                    assert a_resp.status_code == 200, f"Asset failed: {asset_url} -> {a_resp.status_code}"

                # Top toolbar parity menus & modals present in HTML
                for marker in ("台本", "音声", "動画", "書き出し", "アイコン", "modalGlossary", "modalSyntax", "modalVoice", "modalIcons", "modalVideo", "modalVerify"):
                    assert marker in page_resp.text, f"Missing UI marker: {marker}"

                # Verify new GUI human_tools (icons, voice_save, verify, export_pngs, export_video)
                ic_resp = await gui.post(f"{gui_url}/api/tools/comp_slide_icons_list", headers=headers, json={})
                assert ic_resp.status_code == 200
                ic_data = ic_resp.json()["result"]
                assert ic_data["count"] >= 29
                assert "<svg" in ic_data["icons"][0]["svg"]

                vs_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_slide_voice_save",
                    headers=headers,
                    json={"voice": "ja-JP-KeitaNeural", "rate": 10, "pitch": 0},
                )
                assert vs_resp.status_code == 200 and vs_resp.json()["result"]["voice"]["voice"] == "ja-JP-KeitaNeural"

                ver_resp = await gui.post(f"{gui_url}/api/tools/comp_slide_video_verify", headers=headers, json={})
                assert ver_resp.status_code == 200 and ver_resp.json()["result"].get("ok") is True

                png_dir = workspace / "exported_pngs"
                ep_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_slide_export_pngs",
                    headers=headers,
                    json={"folder": str(png_dir)},
                )
                assert ep_resp.status_code == 200 and ep_resp.json()["result"].get("count", 0) >= 1 and any(png_dir.glob("slide_*.png"))

                ev_path = workspace / "exported_gui.mp4"
                ev_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_slide_export_video",
                    headers=headers,
                    json={"path": str(ev_path)},
                )
                assert ev_resp.status_code == 200 and ev_path.is_file()

                # Preview PNG served via /_sdk/data/previews/...
                preview_url = res_prev["images"][0]["preview_url"]
                png_resp = await gui.get(f"{gui_url}{preview_url}")
                assert png_resp.status_code == 200
                assert png_resp.content[:4] == b"\x89PNG"

                # Start comp_slide_listen concurrently and wake it via GUI human_tool
                listen_task = asyncio.create_task(
                    session.call_tool("comp_slide_listen", {"timeout_sec": 10})
                )
                await asyncio.sleep(0.3)
                notify_resp = await gui.post(
                    f"{gui_url}/api/tools/comp_slide_notify_ui",
                    headers=headers,
                    json={"slide_no": 2, "message": "2枚目のバッジをもう少し右にずらして"},
                )
                assert notify_resp.status_code == 200

                listen_res = _parse_mcp_result(await listen_task)
                assert listen_res["ok"] is True
                assert listen_res["event"] == "human_message"
                assert "2枚目のバッジ" in str(listen_res["requests"])
