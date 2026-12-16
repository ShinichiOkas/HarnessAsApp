"""comp-pad 固有のツール。MCP は 2 本（探す・添付）、残りは GUI だけの操作。"""

from __future__ import annotations

from typing import Any

from comp_sdk import App, no_doc_message

from . import board as B
from . import search as S

FIRST_DOC_NAME = "メモ箱"


def register_tools(app: App) -> None:
    def no_doc() -> dict[str, Any]:
        return {"ok": False, "code": "no_doc", "message": no_doc_message(app.manifest.tool_prefix)}

    @app.tool
    async def comp_pad_entries(
        q: str = "", category: str = "", kind: str = "", month: str = "", limit: int = S.LIMIT_DEFAULT, offset: int = 0,
    ) -> dict[str, Any]:
        """メモを新しい順に探す。q は空白区切りですべてを含む物（200 字まで）、category はカテゴリ名（未分類は inbox）、
        kind は image・file・text、month は YYYY-MM。limit は 200 まで、続きは offset で読む。
        カテゴリと月ごとの件数も返す。添付の中身と意味での検索は未実装。"""
        snap = app.board.snapshot()
        if snap is None:
            return no_doc()
        return S.search(snap.doc, q=q, category=category, kind=kind, month=month, limit=limit, offset=offset)

    @app.tool
    async def comp_pad_attachments(action: str = "list", entry_id: str = "") -> dict[str, Any]:
        """メモの添付（スクリーンショット・文書）を扱う。未実装: 呼ぶと code "not_implemented" を返す。"""
        return {"ok": False, "code": "not_implemented", "message": "添付は未実装です。今は文字のメモだけを扱えます。"}

    @app.human_tool
    async def comp_pad_add(text: str) -> dict[str, Any]:
        """書いたメモをまず未分類で残し、待っている AI に仕分けを頼む。"""
        await app.home.ensure_first_doc(FIRST_DOC_NAME)
        snap = app.board.snapshot()
        if snap is None:
            return no_doc()
        done = await app.board.apply([{"action": "add_entry", "text": text}], snap.revision, by="human")
        result = done.to_json()
        if not result.get("ok"):
            return result
        if not done.applied:
            return {"ok": False, "code": "refused", "message": "、".join(f.reason for f in done.failures)}
        entry = done.applied[0]
        asked = await app.notify_agent(f"新しいメモ {entry['id']} の仕分け待ち: {B.one_line(entry['text'], 60)}")
        return {"ok": True, "id": entry["id"], "category": entry["category"], "revision": done.revision,
                "path": snap.path or snap.name, "listening": asked["listening"]}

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
