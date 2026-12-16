"""届いた物をメモにするまで: 添付の取り込み、文字の読み取り、送信、送られなかった添付の後始末。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Coroutine
from datetime import datetime
from pathlib import Path
from typing import Any

from comp_sdk import App, no_doc_message

from . import board as B
from . import reading
from .attachments import LABEL, AttachmentError, Attachments, decode, safe_filename
from .pending import Item, Pending

logger = logging.getLogger(__name__)

FIRST_DOC_NAME = "メモ箱"
FILES_MAX = 20
_EXPIRY_INTERVAL = 30.0
_STABLE_TIMEOUT, _STABLE_POLL = 10.0, 0.2


async def read_text(path: Path) -> str | None:
    """添付の中身を文字にする唯一の口。読めなければ None。

    画像を接続中の AI に読ませる道（`reading.ASK_AI`）と、読み取り方法の設定はまだつないでいない。
    """
    got = await reading.read_file(path, ask_ai=False)
    return got.text if got.status == reading.READ else None


async def wait_until_stable(path: Path) -> bool:
    """書き込みが終わる（大きさが続けて変わらなくなる）まで待つ。"""
    deadline = time.monotonic() + _STABLE_TIMEOUT
    last, same = -1, 0
    while time.monotonic() < deadline:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return False
        except OSError:
            size = -1
        same = same + 1 if size > 0 and size == last else 0
        if same >= 2:
            return True
        last = size
        await asyncio.sleep(_STABLE_POLL)
    return False


class Intake:
    def __init__(self, app: App) -> None:
        self._app = app
        self.files = Attachments(lambda: app.data_dir)
        self.pending = Pending(lambda: app.data_dir)
        self._tasks: set[asyncio.Task[Any]] = set()
        app.on_start(self._start)
        app.on_stop(self._stop)

    # ------------------------------------------------------------ 取り込み
    async def upload(self, files: list[dict[str, Any]]) -> dict[str, Any]:
        """画面から渡されたファイルを、渡された順に取り込み待ちに載せる。文字の読み取りは返事の後に進む。"""
        if not 1 <= len(files) <= FILES_MAX:
            return AttachmentError("bad_files", f"ファイルは 1 回に 1〜{FILES_MAX} 件です（{len(files)} 件）").to_json()
        count, rejected = 0, []
        for f in files:
            name = str(f.get("name", ""))
            try:
                name = safe_filename(name)
                raw = await asyncio.to_thread(decode, f.get("data_base64"))
                await self._take(name, raw, LABEL)
                count += 1
            except AttachmentError as exc:
                rejected.append({"name": name, "code": exc.code, "message": str(exc)})
            except OSError as exc:
                logger.exception("Could not write the upload %s", name)
                rejected.append({"name": name, "code": "write_failed", "message": str(exc)})
        return {"ok": True, "count": count, "rejected": rejected}

    async def take_file(self, source: Path, label: str) -> None:
        """ほかのアプリが書いているかもしれないファイルを、書き終わるのを待って取り込む。"""
        if await wait_until_stable(source):
            await self._take(source.name, source, label)
        else:
            logger.warning("Skipped %s: it vanished or is still being written", source)

    async def _take(self, name: str, content: bytes | Path, label: str) -> None:
        when = datetime.now().astimezone()
        path = await asyncio.to_thread(self.files.keep, name, content, when)
        self.pending.add(label, Path(path).name, path, when)
        self._spawn(self._convert(path), f"read {name}")

    async def _convert(self, path: str) -> None:
        try:
            original = self.files.resolve(path)
            text = await read_text(original)
            if text:
                await asyncio.to_thread(reading.save_beside, original, text)
        except Exception:
            logger.exception("Could not read the text of %s", path)
        finally:
            self.pending.converted(path)  # 読めなくても「変換中」のまま残さない

    def pending_view(self) -> list[dict[str, Any]]:
        return [{**self.files.view(i.attachment()), "converting": i.converting, "detected_at": i.detected_at, "expires_at": i.expires_at}
                for i in self.pending.items()]

    # ------------------------------------------------------------ メモにする
    async def send(self, text: str) -> dict[str, Any]:
        """本文と取り込み待ちの添付を 1 件のメモにし、待っている AI に仕分けを頼む。"""
        if not text.strip() and not self.pending.items():
            return {"ok": False, "code": "empty", "message": "テキストか添付を入力してください"}
        await self._app.home.ensure_first_doc(FIRST_DOC_NAME)
        return await self._note(text, self.pending.take())

    async def _note(self, text: str, items: list[Item], at: str = "") -> dict[str, Any]:
        """未分類のメモを 1 件足す。書けなければ添付を取り込み待ちに戻す。"""
        try:
            snap = self._app.board.snapshot()
            if snap is None:
                return {"ok": False, "code": "no_doc", "message": no_doc_message(self._app.manifest.tool_prefix)}
            op = {"action": "add_entry", "text": text, "at": at, "attachments": [i.attachment() for i in items]}
            done = await self._app.board.apply([op], snap.revision, by="human")
            result = done.to_json()
            if not result.get("ok"):
                return result
            if not done.applied:
                return {"ok": False, "code": "refused", "message": "、".join(f.reason for f in done.failures)}
            self.pending.commit(items)
        finally:
            self.pending.release(items)  # 確定した分には何もしない
        entry = done.applied[0]
        asked = await self._app.notify_agent(f"新しいメモ {entry['id']} の仕分け待ち: {B.title(entry, 60)}")
        return {"ok": True, "id": entry["id"], "category": entry["category"], "revision": done.revision,
                "path": snap.path or snap.name, "listening": asked["listening"]}

    # ------------------------------------------------------------ 裏の仕事
    def _spawn(self, work: Coroutine[Any, Any, None], what: str) -> None:
        async def run() -> None:
            try:
                await work
            except Exception:
                logger.exception("Background work failed: %s", what)

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _start(self) -> None:
        for item in self.pending.restore():
            if item.converting:
                self._spawn(self._convert(item.path), f"read {item.filename}")
        self._spawn(self._expire(), "expire pending attachments")

    async def _expire(self) -> None:
        """期限までに送られなかった添付を、1 件ずつ単独のメモにする。箱が開いていなければ次の回に回す。"""
        while True:
            if self._app.board.snapshot() is not None:
                items = self.pending.take(expired_at=datetime.now().astimezone())
                try:
                    for item in items:
                        await self._alone(item)
                finally:
                    self.pending.release(items)  # 途中で止められた残り
            await asyncio.sleep(_EXPIRY_INTERVAL)

    async def _alone(self, item: Item) -> None:
        try:
            done = await self._note("", [item], at=item.detected_at)
            if not done["ok"]:
                logger.warning("Could not turn %s into a note: %s", item.filename, done.get("message"))
        except Exception:
            logger.exception("Could not turn %s into a note", item.filename)

    async def _stop(self) -> None:
        """残っている添付を未分類のメモにして終わる。書けない分は次の起動で戻る。"""
        for task in self._tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._app.board.snapshot() is not None:
            for item in self.pending.take():
                await self._alone(item)
