"""comp-pad 固有のツール。MCP は 2 本（探す・添付）、残りは GUI だけの操作。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from comp_sdk import App, no_doc_message

from . import board as B
from . import search as S
from .attachments import THUMB_EDGE, AttachmentError, open_in_os
from .intake import Intake


def register_tools(app: App, intake: Intake) -> None:
    files = intake.files

    def no_doc() -> dict[str, Any]:
        return {"ok": False, "code": "no_doc", "message": no_doc_message(app.manifest.tool_prefix)}

    @app.tool
    async def comp_pad_entries(
        q: str = "", category: str = "", kind: str = "", month: str = "", limit: int = S.LIMIT_DEFAULT, offset: int = 0,
    ) -> dict[str, Any]:
        """メモを新しい順に探す。q は空白区切りですべてを含む物（200 字まで。本文と添付の名前を見る）、
        category はカテゴリ名（未分類は inbox）、kind は image・file（それぞれ画像・ほかの添付を含む物）・text（添付の無い物）、
        month は YYYY-MM。limit は 200 まで、続きは offset で読む。カテゴリと月ごとの件数も返す。
        attachments の file は原本の、converted_file は読み取った文字の場所（まだ無ければ空）。添付の中身と意味での検索は未実装。"""
        snap = app.board.snapshot()
        if snap is None:
            return no_doc()
        return await asyncio.to_thread(
            S.search, snap.doc, files, q=q, category=category, kind=kind, month=month, limit=limit, offset=offset)

    @app.tool
    async def comp_pad_attachments(
        action: str = "pending", path: str = "", thumb: bool = False, max_edge: int = THUMB_EDGE,
    ) -> dict[str, Any]:
        """添付を見る。action は pending（まだメモに添えていない添付の一覧）か get（path の 1 件を data URI で返す。
        path は comp_pad_entries の attachments にある物）。thumb=true なら画像を長辺 max_edge（16〜1024）に縮め、
        そうでなければ 8MiB までの原寸。ファイルを直接読めるなら、get より file の場所を読む方が速い。"""
        if action == "pending":
            return {"ok": True, "items": await asyncio.to_thread(intake.pending_view)}
        if action != "get":
            return {"ok": False, "code": "bad_action", "message": "action は pending か get です。"}
        try:
            return await asyncio.to_thread(files.data_uri, path, thumb=thumb, max_edge=max_edge)
        except AttachmentError as exc:
            return exc.to_json()

    @app.human_tool
    async def comp_pad_add(text: str) -> dict[str, Any]:
        """書いたメモを、取り込み待ちの添付と一緒に未分類で残し、待っている AI に仕分けを頼む。"""
        return await intake.send(text)

    @app.human_tool
    async def comp_pad_attach(files: list[dict[str, Any]]) -> dict[str, Any]:
        """ドロップ・貼り付けたファイル（`{name, data_base64}` の並び）を取り込み待ちに載せる。"""
        return await intake.upload(files)

    @app.human_tool
    async def comp_pad_detach(path: str) -> dict[str, Any]:
        """取り込み待ちの添付を 1 件、送る対象から外す（ファイルは残る）。"""
        if not intake.pending.remove(path):
            return {"ok": False, "code": "not_found", "message": f"取り込み待ちにありません: {path}"}
        return {"ok": True, "items": intake.pending_view()}

    @app.human_tool
    async def comp_pad_open(path: str = "") -> dict[str, Any]:
        """添付か読み取った文字を OS の既定のアプリで開く。path が空なら、いま開いている箱のファイル。"""
        snap = app.board.snapshot()
        try:
            if path:
                target = files.resolve(path)
            elif snap is not None and snap.path:
                target = Path(snap.path)
            else:
                return no_doc()
            if app.ui_mode == "headless":
                return {"ok": True, "opened": False, "file": str(target)}
            await asyncio.to_thread(open_in_os, target)
        except AttachmentError as exc:
            return exc.to_json()
        return {"ok": True, "opened": True, "file": str(target)}

    @app.human_tool
    async def comp_pad_ask_sort() -> dict[str, Any]:
        """残っている未分類のメモを、まとめて仕分けるよう AI に頼む。"""
        snap = app.board.snapshot()
        if snap is None:
            return no_doc()
        count = sum(e["category"] == B.INBOX for e in snap.doc["entries"])
        if not count:
            return {"ok": True, "count": 0, "listening": False}
        asked = await app.notify_agent(f"未分類のメモ {count} 件をまとめて仕分けてください。", speaker="human")
        return {"ok": True, "count": count, "listening": asked["listening"]}
