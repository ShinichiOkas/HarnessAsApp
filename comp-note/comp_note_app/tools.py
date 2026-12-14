"""comp-note のアプリ固有ツールの登録。

| ツール | 登録 | MCP (AI) | GUI (人) |
|---|---|---|---|
| `comp_note_sources(action, ...)` | `@app.tool` | 呼べる（list/add/remove/reindex/files/read/search。open は人のみ） | 呼べる |
| `comp_note_export(action, ...)` | `@app.tool` | 呼べる（export / sync / modes） | 呼べる |
| `comp_note_export_dialog(caller, path)` | `@app.human_tool` | **出ない** | GUI 文書メニュー「書き出し…」用 |
| `comp_note_exclude(caller, action, ...)` | `@app.human_tool` | **出ない** | GUI 左ツリーの各ファイル検索除外チェック用 |

MCP 公開ツール合計: 共通 6 本（`docs`, `read`, `write`, `reply`, `listen`, `materials`）＋ 固有 2 本 ＝ 8 本（厳格 8 本）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from comp_sdk import ToolRefused
from comp_sdk.markdown_app import MarkdownFiles

from .expertise import CITATION_RE, MODES, RULES_DIR
from .rag import RagEngine
from .sources import Sources, _fail
from .tree import TreeError

#: 成果物 Markdown 書き出しの上限（20 MB）
EXPORT_MAX_BYTES = 20 * 1024 * 1024


def _modes_info() -> dict[str, Any]:
    citation_rule_path = RULES_DIR / "citation.md"
    citation_rule = citation_rule_path.read_text(encoding="utf-8").strip() if citation_rule_path.is_file() else ""
    return {
        "ok": True,
        "modes": {key: mode.to_json() for key, mode in MODES.items()},
        "citation": {
            "format": "[source: 出どころ#段落]",
            "pattern": CITATION_RE.pattern,
            "rules": citation_rule,
        },
    }


def register_tools(app: Any, *, rag: RagEngine | None = None) -> list[str]:
    """アプリ固有ツール（MCP 2 本 + GUI 専用 2 本）を登録する。"""
    engine = rag or RagEngine(Path(app.data_dir))
    src = Sources(app, engine)
    files = MarkdownFiles(app, max_bytes=EXPORT_MAX_BYTES)

    async def comp_note_sources(
        caller: str,
        action: str = "list",
        path: str = "",
        file: str = "",
        subdir: str = "",
        full: bool = False,
        query: str = "",
        top_k: int = 8,
    ) -> dict[str, Any]:
        """資料フォルダの管理・ツリー走査・ローカル RAG 検索。

        - `action="list"`（既定）: この文書に登録されたフォルダ一覧と索引状態を返す。
        - `action="add"`: フォルダ `path` を登録し、自動でローカル RAG 索引を作成する。
        - `action="remove"`: フォルダ `path` の登録を解除し索引から除去する。
        - `action="reindex"`: フォルダ `path` を再索引する（`full=True` で全再構築）。
        - `action="files"`: フォルダ `path`（任意 `subdir`）のファイル一覧と各ファイルの索引状態・除外状態を返す。
        - `action="read"`: フォルダ `path` 配下の `file` を読み出す（テキスト・Office XML 対応）。
        - `action="open"`: OS 既定アプリで開く（GUI ユーザーのみ）。
        - `action="search"`: 登録済みフォルダ（`path` 指定時はそのフォルダのみ）をローカル RAG 検索し、除外ファイルを除いて引用付きヒットを返す。
        """
        act = (action or "list").strip().lower()
        try:
            if act == "list":
                return await src.do_list()
            if act == "add":
                return await src.do_add(caller, path)
            if act == "remove":
                return await src.do_remove(caller, path)
            if act == "reindex":
                return await src.do_reindex(caller, path, full=bool(full))
            if act == "files":
                return await src.do_files(caller, path, subdir=subdir)
            if act == "read":
                return await src.do_read(caller, path, file=file)
            if act == "open":
                return await src.do_open(caller, path, file=file)
            if act == "search":
                return await src.do_search(query, top_k=top_k, path=path)
            return _fail(
                f"未知の action です: {action!r}（list / add / remove / reindex / files / read / open / search）",
                "bad_request",
            )
        except TreeError as exc:
            return _fail(exc.message, exc.code)

    async def comp_note_export(
        action: str = "export",
        path: str = "",
        source_path: str = "",
    ) -> dict[str, Any]:
        """Markdown 成果物の書き出し・外部ファイル同期（Dual-Lane）・作業モード一覧。

        - `action="export"`（既定）: 開いている Markdown 成果物（末尾印なし）を `path`（空なら `exports/<文書名>.md`）へ書き出す。
        - `action="sync"`: 外部 `.md` ファイル（`source_path`）を読み込んで現在の盤面へ安全に差分反映（`MB.diff`）する。
        - `action="modes"`: 5 モード（`qa` / `summary` / `report` / `edit` / `faq`）の作法と引用ルールを返す。
        """
        act = (action or "export").strip().lower()
        if act == "export":
            return await files.export(path)
        if act == "sync":
            return await files.sync(source_path)
        if act == "modes":
            return await asyncio.to_thread(_modes_info)
        raise ToolRefused(f"未知の action です: {action!r}（export / sync / modes）")

    async def comp_note_export_dialog(caller: str, path: str = "") -> dict[str, Any]:
        """GUI 文書メニュー「書き出し…」から開いている文書を Markdown ファイルへ書き出す。"""
        if caller != "human":
            raise ToolRefused("この操作は GUI からのみ実行できます。")
        return await files.export(path)

    async def comp_note_exclude(
        caller: str,
        action: str = "list",
        folder: str = "",
        rel: str = "",
    ) -> dict[str, Any]:
        """GUI 左ツリーの各ファイル検索除外チェック（`list` / `exclude` / `include`）。"""
        if caller != "human":
            raise ToolRefused("この操作は GUI からのみ実行できます。")
        try:
            return await src.do_exclude(action=action, folder=folder, rel=rel)
        except TreeError as exc:
            return _fail(exc.message, exc.code)

    app.tool(comp_note_sources)
    app.tool(comp_note_export)
    app.human_tool(comp_note_export_dialog)
    app.human_tool(comp_note_exclude)
    return [
        "comp_note_sources",
        "comp_note_export",
        "comp_note_export_dialog",
        "comp_note_exclude",
    ]
