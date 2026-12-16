"""届いた物をメモにするまで: 添付とスクリーンショットの取り込み、送信、送られなかった添付の後始末。"""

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
from .attachments import LABEL, AttachmentError, Attachments, decode, safe_filename
from .pending import Item, Pending
from .reading.ndl_ocr import is_available, reset_engine
from .screenshots import Watcher, default_folders
from .settings import BadSetting, Settings
from .texts import Texts

logger = logging.getLogger(__name__)

FIRST_DOC_NAME = "メモ箱"
SCREENSHOT = "スクリーンショット"
FILES_MAX = 20
_EXPIRY_INTERVAL = 30.0
_STABLE_TIMEOUT, _STABLE_POLL = 10.0, 0.2
#: 仕分けの知らせに書く添付の数
_HINTS_MAX = 5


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
        self.settings = Settings(lambda: app.data_dir, app.environ)
        self.texts = Texts(app, self.files, self.settings)
        self._watcher = Watcher(lambda: app.data_dir, lambda path: self.take_file(path, SCREENSHOT))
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

    async def take_file(self, source: Path, label: str) -> bool:
        """ほかのアプリが書いているかもしれないファイルを、書き終わるのを待って取り込む。取り込めたかを返す。"""
        if not await wait_until_stable(source):
            logger.warning("Skipped %s: it vanished or is still being written", source)
            return False
        await self._take(source.name, source, label)
        return True

    async def _take(self, name: str, content: bytes | Path, label: str) -> None:
        when = datetime.now().astimezone()
        path = await asyncio.to_thread(self.files.keep, name, content, when)
        self.pending.add(label, Path(path).name, path, when)
        self._spawn(self._convert(path), f"read {name}")

    async def _convert(self, path: str) -> None:
        try:
            await self.texts.read(path)
        except Exception:
            logger.exception("Could not read the text of %s", path)
        finally:
            self.pending.converted(path)  # 読めなくても「変換中」のまま残さない

    def pending_view(self) -> list[dict[str, Any]]:
        return [{**self.files.view(i.attachment()), "converting": i.converting, "detected_at": i.detected_at, "expires_at": i.expires_at}
                for i in self.pending.items()]

    # ------------------------------------------------------------ スクリーンショットの見張りと設定
    async def opened(self) -> dict[str, Any]:
        """人が窓を開いた。ここから見張る。ホストが起動しただけ・AI が使っただけでは、人の画面を写した物を取り込まない。"""
        if self.settings.watching() and not self._watcher.running:
            self._watcher.start(await self._folders())
        return await self.settings_view()

    async def _folders(self) -> list[Path]:
        chosen = self.settings.watch_dirs()
        if not chosen and self._app.ui_mode != "headless":  # 画面の無い起動では、本物の保存先に触れない
            chosen = await asyncio.to_thread(default_folders)
        return list(dict.fromkeys([await asyncio.to_thread(p.resolve) for p in chosen]))

    async def settings_view(self) -> dict[str, Any]:
        view = self.settings.view()
        folders = [{"path": str(p), "exists": await asyncio.to_thread(p.is_dir)} for p in await self._folders()]
        return {"ok": True, **view, "watching": self._watcher.running, "folders": folders,
                "ndlocr_ready": await asyncio.to_thread(is_available, view["ndlocr_dir"])}

    async def change_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        before = self.settings.view()
        try:
            self.settings.change(values)
        except BadSetting as exc:
            return {"ok": False, "code": "bad_setting", "message": str(exc)}
        after = self.settings.view()
        if after["ndlocr_dir"] != before["ndlocr_dir"]:
            reset_engine()
        if not after["watch"]:
            self._watcher.stop()
        elif not self._watcher.running or after["watch_dir"] != before["watch_dir"]:
            self._watcher.start(await self._folders(), start_over=True)
        return await self.settings_view()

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
        hints = "".join(f"\n一緒に届いた添付: {self._hint(i)}" for i in items[:_HINTS_MAX])
        asked = await self._app.notify_agent(f"新しいメモ {entry['id']} の仕分け待ち: {B.title(entry, 60)}{hints}")
        return {"ok": True, "id": entry["id"], "category": entry["category"], "revision": done.revision,
                "path": snap.path or snap.name, "listening": asked["listening"]}

    def _hint(self, item: Item) -> str:
        summary = self.files.view(item.attachment())["summary"]
        return f"{item.label}: {item.filename}（{item.detected_at[11:19]}）" + (f" — {summary}" if summary else "")

    # ------------------------------------------------------------ 裏の仕事
    def reread(self, paths: list[str], engine: str) -> None:
        self._spawn(self.texts.reread(paths, engine), f"reread {len(paths)} images")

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
            if item.converting and self.files.text(item.path):  # 読み終えた直後に落ちた。AI が読んだ物をもう一度読まない
                self.pending.converted(item.path)
            elif item.converting:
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
        await self._watcher.finish()
        for task in self._tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._app.board.snapshot() is not None:
            for item in self.pending.take():
                await self._alone(item)
