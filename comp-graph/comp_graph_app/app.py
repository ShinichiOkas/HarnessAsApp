"""comp-graph の組み立て。

順序: `app.gui`（Lazy GUI: `open_on_start=False`）→ `app.whiteboard(...)` →
`app.expertise(**EXPERTISE_KWARGS)` → アプリ固有ツール（`register_tools`）。
`whiteboard` を呼ぶと SDK が共通 MCP ツール 6 本（`comp_graph_docs`・`_read`・`_write`・`_reply`・`_listen`・`_materials`）を登録し、
`register_tools` が固有 MCP ツール 2 本（`comp_graph_layout`・`comp_graph_export_home`）と人専用 1 本（`comp_graph_export`）を登録する。
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from comp_sdk import App

from . import board as B
from .expertise import EXPERTISE_KWARGS
from .tools import register_tools

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent  # comp_app.json のあるフォルダ（web/ もここ）


#: `app.whiteboard(...)` に渡す組。
WHITEBOARD_KWARGS = dict(
    format=B.FORMAT_NAME,
    suffix=B.SUFFIX,
    scratchpad=B.SCRATCHPAD,
    empty=B.empty,
    apply=B.apply,
    touches=B.touches,
    sniff=B.sniff,
    load=B.load,
    dump=B.dump,
    render_for_llm=B.render_for_llm,
    describe=B.describe,
    diff=B.diff,
    restore=B.restore,
)


def wire_whiteboard(app: App) -> object:
    """盤を持つ（`board.py` のフックを全部渡す）。返りは盤（`app.board`）。"""
    return app.whiteboard(**WHITEBOARD_KWARGS)


def build_app(environ: Mapping[str, str] | None = None, root: Path | None = None) -> App:
    """comp-graph の `App` インスタンスを構築する。`root` はテスト用の上書きパス。"""
    base = Path(root) if root is not None else ROOT
    app = App(base, environ=environ)
    app.gui(base / "web", open_on_start=False)
    wire_whiteboard(app)
    app.expertise(**EXPERTISE_KWARGS)
    register_tools(app)
    return app
