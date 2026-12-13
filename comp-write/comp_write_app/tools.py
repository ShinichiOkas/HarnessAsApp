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
import os
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused
from comp_sdk import markdown_board as MB

from . import config, images
from .config import get_images_dir, get_settings_path
from .portable_images import internalize

logger = logging.getLogger("comp_write.tools")

#: 書き出しの中身の上限（画像を埋め込むと大きくなる。誤って巨大な物を書かない）
EXPORT_MAX_BYTES = 200 * 1024 * 1024


def _md_path(raw: str) -> Path:
    p = Path(raw.strip())
    return p if p.suffix.lower() == ".md" else p.with_suffix(".md")


def _failed(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


def _build_embedded_bytes(text: str) -> bytes:
    content = images.embed_as_data_uris(text)
    data = content.encode("utf-8")
    if len(data) > EXPORT_MAX_BYTES:
        raise ToolRefused(f"書き出す中身が大きすぎます（{EXPORT_MAX_BYTES // (1024 * 1024)}MB まで）。")
    return data


def _write_bytes_atomic(target: Path, data: bytes) -> dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except OSError as e:
        logger.error("degraded: export to %s failed: %s", target, e)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ToolRefused(f"書き出せませんでした（{e}）。") from e
    logger.info("exported the embedded document: %s (%d bytes)", target, len(data))
    return {
        "ok": True,
        "status": "ok",
        "file_path": str(target.absolute()),
        "file_name": target.name,
        "size": len(data),
    }


def export_to_path(path: str, text: str) -> dict[str, Any]:
    """`text` の画像を base64 埋め込みして絶対パス `path` へ書き出す。断るときは `ToolRefused`。"""
    if not isinstance(path, str) or not path.strip() or not os.path.isabs(path.strip()):
        raise ToolRefused("書き出し先のパス（絶対パス）が要ります。")
    target = _md_path(path)
    data = _build_embedded_bytes(text)
    return _write_bytes_atomic(target, data)


async def _export_document(app: Any, path: str = "") -> dict[str, Any]:
    """現在開いている文書を画像埋め込み単一 `.md` として書き出す。`path` が空なら住み家の `exports/<文書名>.md`。"""
    board = app.board
    if board is None:
        raise ToolRefused("盤がまだ使えません（アプリの準備中です）。")
    snap = board.snapshot()
    if snap is None:
        raise ToolRefused("文書が開いていません。comp_write_docs の open か new で開くか作ってください。")
    text = MB.text_of(snap.doc)
    cleaned = (path or "").strip()
    if cleaned:
        return await asyncio.to_thread(export_to_path, cleaned, text)
    data = await asyncio.to_thread(_build_embedded_bytes, text)
    home = app.home
    if home is not None:
        filename = f"{snap.name}.md"
        target = await home.write_export(filename, data)
        logger.info("exported the embedded document to home exports: %s (%d bytes)", target, len(data))
        return {
            "ok": True,
            "status": "ok",
            "file_path": str(target.absolute()),
            "file_name": target.name,
            "size": len(data),
        }
    fallback = Path(app.data_dir) / "exports" / f"{snap.name}.md"
    return await asyncio.to_thread(_write_bytes_atomic, fallback, data)


async def _sync_from_file(app: Any, source_path: str) -> dict[str, Any]:
    """Dual-Lane: 外部 `.md` ファイルを読み込み、現在の盤面へ差分適用して GUI をライブ更新する。"""
    cleaned = (source_path or "").strip().strip('"')
    if not cleaned:
        raise ToolRefused("sync には source_path（読み込む .md ファイルのパス）が必要です。")
    src = Path(cleaned)
    if not src.is_file():
        raise ToolRefused(f"ファイルが見つかりません: {src}")
    board = app.board
    if board is None:
        raise ToolRefused("盤がまだ使えません（アプリの準備中です）。")
    snap = board.snapshot()
    if snap is None:
        raise ToolRefused("文書が開いていません。先に comp_write_docs の open か new で文書を開いてください。")
    try:
        raw = await asyncio.to_thread(src.read_bytes)
        internal = internalize(raw, str(src))
        new_doc, _how = await asyncio.to_thread(MB.from_file, internal)
    except Exception as exc:  # noqa: BLE001
        raise ToolRefused(f"外部ファイルを読めませんでした（{type(exc).__name__}: {exc}）。") from exc

    ops = MB.diff(snap.doc, new_doc)
    if not ops:
        return {
            "ok": True,
            "changed": False,
            "revision": snap.revision,
            "source_path": str(src.resolve()),
            "applied": 0,
            "summary": "変更なし",
        }
    res = await board.apply(
        ops,
        snap.revision,
        by="agent",
        note=f"外部ファイルから同期: {src.name}",
        on_conflict="drop",
    )
    out = res.to_json()
    out["changed"] = bool(getattr(res, "applied", ()))
    out["source_path"] = str(src.resolve())
    return out


def register_tools(app: Any) -> list[str]:
    """アプリ固有ツールを登録する。返りは登録したツール名のリスト。"""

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
            return await _export_document(app, path=path)
        if act == "sync":
            return await _sync_from_file(app, source_path=source_path)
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
        return await _export_document(app, path=path)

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
