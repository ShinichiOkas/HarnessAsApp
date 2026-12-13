"""comp-write の組み立て。

順序: `app.gui`（Lazy GUI: `open_on_start=False`）→ `config.configure` → `app.serve_data("images", ...)` →
`app.whiteboard(...)`（盤は SDK の Markdown の盤の型 `comp_sdk.markdown_board`）→ `app.expertise(**EXPERTISE_KWARGS)`
→ アプリ固有ツール（`register_tools`）。

`whiteboard` を呼ぶと SDK が共通 MCP ツール 6 本（`comp_write_docs`・`_read`・`_write`・`_reply`・`_listen`・`_materials`）を登録し、
`register_tools` が固有 MCP ツール 2 本（`comp_write_images`・`comp_write_export`）と
GUI 専用ツール 2 本（`comp_write_export_dialog`・`comp_write_settings`）を登録する。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from comp_sdk import App
from comp_sdk import markdown_board as MB

from . import config
from .expertise import EXPERTISE_KWARGS
from .portable_images import make_layer
from .tools import register_tools

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent  # comp_app.json のあるフォルダ（web/ もここ）
logger = logging.getLogger("comp_write.app")

#: 盤の文書の形の名前
FORMAT_NAME = "comp-write/1"
#: 通常起動の住み家 = `app.data_dir / "docs"`
SCRATCHPAD = "docs"
#: 初期起動時に文書が 0 件のときに作る文書名
FIRST_DOC_NAME = "無題"


def wire_whiteboard(app: App) -> object:
    """盤を持つ（Markdown の盤の型のフックを全部渡す）。返りは盤（`app.board`）。"""
    kw = MB.whiteboard_kwargs(format=FORMAT_NAME, scratchpad=SCRATCHPAD)
    # 住み家の `.md` の画像の参照は `.md` の隣の `<文書名>.assets/` への相対参照にする（盤の中は `/api/images/…` のまま・
    # 版の写し `dump` は変えない）。`dump` は共有の関数なので write 用の薄い包みに `file_layer` を付ける
    layer = make_layer(config.get_images_dir)

    def dump(doc: Any) -> bytes:
        return MB.dump(doc)

    dump.file_layer = layer  # type: ignore[attr-defined]
    kw["dump"] = dump
    return app.whiteboard(**kw)


async def _ensure_initial_doc(app: App) -> None:
    """起動時に文書が開いておらず、住み家に文書が 0 件なら初期文書を作成して開く。"""
    if app.board is None or app.home is None:
        return
    if app.board.snapshot() is not None:
        return
    try:
        docs = await app.home.list_docs()
        if isinstance(docs, list) and len(docs) > 0:
            return
    except Exception:  # noqa: BLE001
        return
    res = await app.home.new_doc(FIRST_DOC_NAME, by="human")
    if getattr(res, "ok", True) is False:
        logger.warning("cannot create initial document: %s", getattr(res, "message", res))
    else:
        logger.info("created initial document %r", FIRST_DOC_NAME)


def build_app(environ: Mapping[str, str] | None = None, root: Path | None = None) -> App:
    """comp-write の `App` インスタンスを構築する。`root` はテスト用の上書きパス。"""
    base = Path(root) if root is not None else ROOT
    app = App(base, environ=environ)
    app.gui(base / "web", open_on_start=False)
    config.configure(lambda: app.data_dir)
    app.serve_data("images", app.data_dir / "images")
    wire_whiteboard(app)
    app.expertise(**EXPERTISE_KWARGS)
    register_tools(app)

    @app.on_start
    async def _on_start() -> None:
        await _ensure_initial_doc(app)

    return app
