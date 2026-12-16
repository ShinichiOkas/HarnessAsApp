"""添付の文字: 接続中の AI かアプリの中の OCR で読み、原本の隣の `<名前>.md` に残す。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from comp_sdk import App
from comp_sdk.files import keep_generation

from . import reading
from .attachments import AttachmentError, Attachments
from .settings import Settings

logger = logging.getLogger(__name__)

#: AI に画像を渡してから、答えを待つ長さ。取り込み待ちの期限（5 分）より短くする
ANSWER_WAIT = 120.0
#: アプリの中だけで読める方法
LOCAL_ENGINES = ("windows", "ndl")
_LIST_MAX = 200
_REPLACED = "replaced-texts"
_KEEP = 5
#: 文字が無いのと同じ扱いにする中身。以前のアプリが、読み取りの失敗を文字として残した物
_BROKEN = re.compile(r"""\{\}$|\{['"]statusCode['"]""")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class _Run:
    """アプリが 1 枚を読んでいる間。その間に AI が書けば `by_ai` が立ち、アプリは読んだ物を捨てる。"""

    original: Path
    by_ai: bool = False


class Texts:
    def __init__(self, app: App, files: Attachments, settings: Settings) -> None:
        self._app = app
        self._files = files
        self._settings = settings
        self._asked: dict[str, asyncio.Future[bool]] = {}
        self._runs: list[_Run] = []
        self._saving = asyncio.Lock()
        self._ai_silent = False

    # ------------------------------------------------------------ 読む
    async def read(self, path: str) -> None:
        """取り込んだ 1 件を文字にする。画像は、設定が vision で AI がいれば AI に頼み、だめなら Windows の OCR で読む。"""
        original = self._files.resolve(path)
        path = self._files.relative(original)
        ocr = self._settings.ocr()
        with self._reading(original) as run:
            got = await reading.read_file(original, ocr, ask_ai=self._ai_is_there())
            if run.by_ai:
                return  # 頼む前に書いてくれた
            if got.status == reading.ASK_AI:
                answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
                self._asked[path] = answer
                try:
                    if await self._ask(path, answer):
                        return
                    got = await reading.read_file(original, ocr, ask_ai=False)
                finally:
                    self._asked.pop(path, None)
            if got.status == reading.READ:
                await self._keep(run, got.text)

    @contextlib.contextmanager
    def _reading(self, original: Path) -> Iterator[_Run]:
        run = _Run(original)
        self._runs.append(run)
        try:
            yield run
        finally:
            self._runs.remove(run)

    async def _keep(self, run: _Run, text: str) -> None:
        """アプリが読んだ文字を残す。読んでいる間に AI が書いていれば、そちらを残す。"""
        async with self._saving:
            if not run.by_ai:
                await asyncio.to_thread(self._save, run.original, text)

    def _ai_is_there(self) -> bool:
        """頼めば答えそうか。待ち受け中か、直前まで働いていて、次の待ち受けで受け取りそうか。"""
        now = self._app.whiteboard_instance.presence()
        if now.listening:
            self._ai_silent = False
        return now.listening or ("agent" in now.active and not self._ai_silent)

    async def _ask(self, path: str, answer: asyncio.Future[bool]) -> bool:
        sent = await self._app.notify_agent(
            f"画像 {Path(path).name} の文字を読んでください。"
            f"comp_pad_attachments(action=\"get\", path={json.dumps(path, ensure_ascii=False)}) で画像を受け取り、"
            "読んだ文字を action=\"write_text\" で返します。")
        if not sent["ok"]:
            return False
        await asyncio.wait({answer}, timeout=ANSWER_WAIT)
        if not answer.done():
            logger.info("No answer from the AI for %s; reading it here", path)
            self._ai_silent = True
            return False
        return answer.result()

    async def write(self, path: str, text: str) -> dict[str, Any]:
        """AI が画像から読んだ文字を受け取る。頼んでいない画像・もう読めている画像でもよい。"""
        original = self._image(path)
        path = self._files.relative(original)
        got = reading.from_ai(text)
        if got.status == reading.READ:
            async with self._saving:
                await asyncio.to_thread(self._save, original, got.text)
                for run in self._runs:
                    run.by_ai = run.by_ai or run.original == original
        self._ai_silent = False
        answer = self._asked.get(path)
        if answer is not None and not answer.done():
            answer.set_result(got.status == reading.READ)
        waiting = [p for p, a in self._asked.items() if not a.done()]
        if got.status != reading.READ:
            return {"ok": False, "code": "empty", "message": got.reason, "waiting": waiting}
        return {"ok": True, "file": str(self._files.converted(path) or ""), "waiting": waiting}

    def _image(self, path: str) -> Path:
        original = self._files.resolve(path)
        if not reading.is_image(original):
            raise AttachmentError("not_image", f"画像ではありません: {original.name}")
        return original

    def _save(self, original: Path, text: str) -> None:
        old = original.with_name(original.name + ".md")
        keep_generation(old, self._app.data_dir / _REPLACED / original.parent.name, keep=_KEEP)
        reading.save_beside(original, text)

    # ------------------------------------------------------------ 読み直す
    def unread(self, *, date: str = "", everything: bool = False) -> list[str]:
        """文字の無い画像（`everything` なら全部）を、日付の新しい順に。"""
        if date and not _DAY.fullmatch(date):
            raise AttachmentError("bad_date", "date は YYYY-MM-DD の形です。")
        return [p for p in self._files.images(date or "*") if everything or not (t := self._files.text(p)) or _BROKEN.match(t)]

    def unread_view(self, *, date: str, everything: bool) -> dict[str, Any]:
        paths = self.unread(date=date, everything=everything)
        items = [{"path": p, "file": str(self._files.resolve(p))} for p in paths[:_LIST_MAX]]
        return {"ok": True, "total": len(paths), "items": items}

    async def reread(self, paths: list[str], engine: str) -> None:
        """アプリの中の OCR で読み直す。読めなければ、前の文字を残す。"""
        ocr = reading.OcrConfig(engine, self._settings.ocr().ndlocr_dir)
        failed = []
        for path in paths:
            original = self._image(path)
            with self._reading(original) as run:
                got = await reading.read_file(original, ocr, ask_ai=False)
                if got.status == reading.READ:
                    await self._keep(run, got.text)
            if got.status != reading.READ:
                failed.append(f"{original.name}（{got.reason}）")
        more = f" ほか {len(failed) - 3} 件" if len(failed) > 3 else ""
        await self._app.notify_agent(
            f"画像の文字の読み直しが終わりました: 成功 {len(paths) - len(failed)} 件、失敗 {len(failed)} 件"
            + (f" — {'、'.join(failed[:3])}{more}" if failed else ""), wake_listener=False)
