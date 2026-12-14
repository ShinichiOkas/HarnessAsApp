"""comp-write のアプリ固有ツールの登録。

| ツール | 登録 | MCP (AI) | GUI (人) |
|---|---|---|---|
| `comp_write_images(action, ...)` | `@app.tool` | 呼べる（list / add / get / delete） | 呼べる |
| `comp_write_export(action, ...)` | `@app.tool` | 呼べる（export / sync / info） | 呼べる |
| `comp_write_export_dialog(caller, path)` | `@app.human_tool` | **出ない** | GUI 文書メニューからの単一 .md 書き出し |
| `comp_write_settings(caller, image_max_edge)` | `@app.human_tool` | **出ない** | GUI 文書メニューからの設定参照・変更 |

MCP 公開ツール合計: 共通 6 本（`docs`, `read`, `write`, `reply`, `listen`, `materials`）＋ 固有 2 本 ＝ 8 本（上限 8）。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import mimetypes
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused
from comp_sdk.markdown_app import MarkdownFiles

from . import config, images
from .config import get_images_dir, get_settings_path
from .portable_images import internalize

logger = logging.getLogger(__name__)

#: 書き出しの中身の上限（画像を埋め込むと大きくなる。誤って巨大な物を書かない）
EXPORT_MAX_BYTES = 200 * 1024 * 1024


def _failed(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


def register_tools(app: Any) -> list[str]:
    """アプリ固有ツールを登録する。返りは登録したツール名のリスト。"""
    files = MarkdownFiles(
        app,
        max_bytes=EXPORT_MAX_BYTES,
        encode=images.embed_as_data_uris,
        decode=lambda raw, src: internalize(raw, str(src)),
    )

    async def max_edge() -> int:
        return await asyncio.to_thread(config.load_image_max_edge)

    async def comp_write_images(
        action: str = "list",
        name: str = "",
        data: str = "",
        mime_type: str = "",
        filename: str = "",
    ) -> dict[str, Any]:
        """文書に貼る画像。action='list' で一覧（新しい順・本文での参照 url つき）、'add' で data（base64）・mime_type・filename の画像を取り込む（長辺は設定 image_max_edge まで縮める）、'get' で name の画像を base64 で返す、'delete' で name の画像を消す。本文では ![](url) で参照する。"""
        if action == "list":
            return {
                "ok": True,
                "images": await asyncio.to_thread(images.list_images),
                "max_edge": await max_edge(),
            }
        if action == "add":
            if mime_type and not mime_type.startswith("image/"):
                logger.info("Skipped a non-image upload: %s (%s)", filename, mime_type)
                return _failed(f"画像ではありません: {mime_type}")
            edge = await max_edge()
            try:
                entry = await asyncio.to_thread(images.save_image_b64, data, mime_type, filename or None, edge)
            except (binascii.Error, ValueError) as e:
                logger.info("Refused an image whose data is not base64 (%s)", e)
                return _failed("画像のデータを読めません（base64 ではありません）")
            except Exception as e:  # noqa: BLE001
                logger.error("Failed to save image: %s", e)
                return _failed(f"画像を保存できませんでした: {e}")
            return {"ok": True, "image": entry}
        if action in ("get", "delete"):
            if not name or name != Path(name).name or name in (".", ".."):
                return _failed(f"画像の名前が正しくありません: {name}")
            if action == "delete":
                if not await asyncio.to_thread(images.delete_image, name):
                    return _failed(f"画像がありません: {name}")
                return {"ok": True}
            p = get_images_dir() / name
            if not await asyncio.to_thread(p.is_file):
                return _failed(f"画像がありません: {name}")
            raw = await asyncio.to_thread(p.read_bytes)
            mime = mimetypes.guess_type(name)[0] or "image/png"
            return {"ok": True, "name": name, "mime_type": mime, "data": base64.b64encode(raw).decode("ascii")}
        return _failed(f"未知の action です: {action}（list / add / get / delete）")

    async def comp_write_export(
        action: str = "export",
        path: str = "",
        source_path: str = "",
        max_edge: int = 0,
    ) -> dict[str, Any]:
        """文書の書き出し・外部ファイル同期（Dual-Lane）・設定情報の取得。

        - `action="export"`（既定）: 開いている文書を画像 base64 埋め込み単一 `.md` として `path`（空なら `exports/<文書名>.md`）へ書き出す。
        - `action="sync"`: 外部 `.md` ファイル（`source_path`）を読み込んで現在の盤面へ安全に差分反映し、GUI をライブ更新する。
        - `action="info"`: 現在の作業文書情報・画像フォルダパス・`image_max_edge` 設定を返す（`max_edge > 0` を渡すと設定も更新する）。
        """
        act = (action or "export").strip().lower()
        if act == "export":
            return await files.export(path)
        if act == "sync":
            return await files.sync(source_path)
        if act == "info":
            if max_edge and max_edge > 0:
                try:
                    edge = await asyncio.to_thread(config.save_image_max_edge, int(max_edge))
                except ValueError as exc:
                    raise ToolRefused(str(exc)) from exc
            else:
                edge = await asyncio.to_thread(config.load_image_max_edge)
            snap = app.board.snapshot() if app.board is not None else None
            home = app.home.home.to_json() if app.home is not None else None
            return {
                "ok": True,
                "doc": snap.doc_json() if snap is not None else None,
                "home": home,
                "images_dir": str(get_images_dir()),
                "settings_path": str(get_settings_path()),
                "image_max_edge": edge,
            }
        raise ToolRefused(f"未知の action です: {action}（export / sync / info）")

    async def comp_write_export_dialog(caller: str, path: str = "") -> dict[str, Any]:
        """GUI 文書メニューの「書き出し（画像埋め込み単一 .md）」から指定パス（空なら exports/<文書名>.md）へ書き出す。"""
        if caller != "human":
            raise ToolRefused("この操作は GUI からのみ実行できます。")
        return await files.export(path)

    async def comp_write_settings(caller: str, image_max_edge: int | None = None) -> dict[str, Any]:
        """GUI 文書メニューの「設定を見る」から現在の `image_max_edge` と `images_dir` を取得・更新する。"""
        if caller != "human":
            raise ToolRefused("この操作は GUI からのみ実行できます。")
        if image_max_edge is not None:
            try:
                edge = await asyncio.to_thread(config.save_image_max_edge, int(image_max_edge))
            except (TypeError, ValueError) as exc:
                raise ToolRefused(str(exc)) from exc
        else:
            edge = await asyncio.to_thread(config.load_image_max_edge)
        return {
            "ok": True,
            "image_max_edge": edge,
            "images_dir": str(get_images_dir()),
            "settings_path": str(get_settings_path()),
        }

    app.tool(comp_write_images)
    app.tool(comp_write_export)
    app.human_tool(comp_write_export_dialog)
    app.human_tool(comp_write_settings)
    return [
        "comp_write_images",
        "comp_write_export",
        "comp_write_export_dialog",
        "comp_write_settings",
    ]
