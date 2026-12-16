"""comp-pad 固有のツール。MCP は 2 本（探す・添付）、残りは GUI だけの操作。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from comp_sdk import App, ToolImage, no_doc_message

from . import board as B
from . import search as S
from .attachments import THUMB_EDGE, AttachmentError, open_in_os
from .intake import Intake
from .reading import AI_PROMPT, is_image
from .recall import TOP_DEFAULT, Recall
from .texts import LOCAL_ENGINES
from .transfer import Transfer


def register_tools(app: App, intake: Intake, recall: Recall, transfer: Transfer) -> None:
    files = intake.files

    def no_doc() -> dict[str, Any]:
        return {"ok": False, "code": "no_doc", "message": no_doc_message(app.manifest.tool_prefix)}

    @app.tool
    async def comp_pad_entries(
        caller: str, action: str = "find", q: str = "", category: str = "", kind: str = "", month: str = "",
        start: str = "", end: str = "", topic: str = "", oldest_first: bool = False, limit: int = 0, offset: int = 0,
        path: str = "", dry_run: bool = True,
    ) -> dict[str, Any]:
        """メモを探す・取り出す・思い出す・ファイルと行き来する。action は次のどれか。
        find: 新しい順（oldest_first=true なら古い順）に探す。q は空白区切りですべてを含む物（200 字まで。本文・添付の名前・
        画像から読み取った文字・文書の中身を見る）、category はカテゴリ名（未分類は inbox）、kind は image・file
        （それぞれ画像・ほかの添付を含む物）・text（添付の無い物）、month は YYYY-MM、start と end は期間（YYYY-MM-DD。両端を含む）、
        topic はカテゴリ名か中身に含む 1 語。1 回に limit 件（省くと 50、200 まで）。has_more の間は offset を進めて続きを読む。
        カテゴリと月ごとの件数も返す。attachments の file は原本の、converted_file は読み取った文字の場所（まだ無ければ空）。
        matches は当たった所と前後の抜粋で、where は text（本文）・name（添付の名前）・ocr（画像の文字）・file_text（文書の中身）。
        recall: 言葉が違っても q（文でよい）に意味の近い物を思い出す。past は過去の月を意味で、past_by_words は語の重なりで、
        recent は当月を文字の一致（どれか 1 語）で見つけた物。start・end で絞れる。limit は省くと 8。
        export: 箱の全部を、月とカテゴリごとの Markdown と添付にして、path（省くとアプリの exports）の中の新しいフォルダーに書き出す。
        import: path のフォルダーにあるその形のメモを箱に足す。path はユーザーに聞く。初めは dry_run=true のまま件数を見せ、
        承知をもらってから dry_run=false で取り込む。二度取り込んでも増えず、元のファイルは変えない。"""
        snap = app.board.snapshot()
        match action:
            case "export":
                return await transfer.export(path)
            case "import":
                return await transfer.bring_in(path, dry_run=dry_run, by=caller)
            case "find" | "recall" if snap is None:
                return no_doc()
            case "find":
                return await asyncio.to_thread(
                    S.search, snap.doc, files, q=q, category=category, kind=kind, month=month, start=start, end=end,
                    topic=topic, oldest_first=oldest_first, limit=limit or S.LIMIT_DEFAULT, offset=offset)
            case "recall":
                return await recall.search(snap.doc_id, snap.doc, q, start=start, end=end, top=limit or TOP_DEFAULT)
        return {"ok": False, "code": "bad_action", "message": "action は find・recall・export・import のどれかです。"}

    @app.tool
    async def comp_pad_attachments(
        caller: str, action: str = "pending", path: str = "", thumb: bool = False, max_edge: int = THUMB_EDGE,
        text: str = "", date: str = "", everything: bool = False, engine: str = "windows",
    ) -> dict[str, Any] | ToolImage:
        """添付を見る・画像の文字を読む。path は comp_pad_entries の attachments か、下の一覧にある物。action は次のどれか。
        pending: まだメモに添えていない添付の一覧。
        get: path の 1 件を受け取る。画像は見える形で届く（thumb=true なら長辺 max_edge〔16〜1024〕に縮める）。ほかは 8MiB までの data URI。
        write_text: 画像 path からあなたが読んだ文字 text を残す。検索と要約に使われる。waiting は、まだ読むのを待っている画像。
        unread: 文字の無い画像の一覧。date（YYYY-MM-DD）で絞り、everything=true なら読めている物も含む。
        reread: アプリの中の OCR（engine は windows か ndl）で読み直し、前の文字を置き換える。path の 1 件か、unread と同じ絞り方の全部。"""
        try:
            match action:
                case "pending":
                    return {"ok": True, "items": await asyncio.to_thread(intake.pending_view)}
                case "get":
                    return await get(path, thumb=thumb, max_edge=max_edge, for_ai=caller == "agent")
                case "write_text":
                    return await intake.texts.write(path, text)
                case "unread":
                    return await asyncio.to_thread(intake.texts.unread_view, date=date, everything=everything)
                case "reread" if engine in LOCAL_ENGINES:
                    paths = [path] if path else await asyncio.to_thread(intake.texts.unread, date=date, everything=everything)
                    if path:
                        files.resolve(path)
                    if paths:
                        intake.reread(paths, engine)
                    return {"ok": True, "started": len(paths), "message": "裏で読み直し、終わったら会話に出します" if paths else "読み直す画像がありません"}
                case "reread":
                    return {"ok": False, "code": "bad_engine", "message": "engine は windows か ndl です。自分で読むなら get と write_text を使います。"}
        except AttachmentError as exc:
            return exc.to_json()
        return {"ok": False, "code": "bad_action", "message": "action は pending・get・write_text・unread・reread のどれかです。"}

    async def get(path: str, *, thumb: bool, max_edge: int, for_ai: bool) -> dict[str, Any] | ToolImage:
        mime, raw = await asyncio.to_thread(files.content, path, thumb=thumb, max_edge=max_edge, for_ai=for_ai)
        image = ToolImage(raw, mime, {"ok": True})
        if not is_image(Path(path)):
            return image.to_json()
        if for_ai and not thumb and not files.text(path):
            return ToolImage(raw, mime, {"ok": True, "unread": AI_PROMPT + '読んだ文字は action="write_text" で返してください。'})
        return image

    @app.human_tool
    async def comp_pad_opened() -> dict[str, Any]:
        """窓が開いた。設定が有効なら、スクリーンショットの見張りを始める。返りは設定と見張りの様子。"""
        return await intake.opened()

    @app.human_tool
    async def comp_pad_settings(values: dict[str, Any]) -> dict[str, Any]:
        """設定（watch・watch_dir・ocr_engine・ndlocr_dir）のうち、渡した物を変える。すぐに効く。"""
        return await intake.change_settings(values)

    @app.human_tool
    async def comp_pad_fetch_model() -> dict[str, Any]:
        """意味検索のモデル（約 250 MB）をインターネットから取ってくる。"""
        return await recall.fetch_model()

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
