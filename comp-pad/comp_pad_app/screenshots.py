"""撮ったスクリーンショットの見張り: OS の保存先を見つけ、新しく現れた PNG を 1 度ずつ渡す。

保存先のフォルダーは OS に聞く。ホームの下を推測しない。
見張っていない間に撮った物は、直近 10 分の分だけを拾い直す。取り込んだ物を `screenshots.json` に残すので、
起動し直しても、途中で落ちても、同じ物を 2 度は取り込まない。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path

from comp_sdk.files import write_json

logger = logging.getLogger(__name__)

FILE = "screenshots.json"
WINDOW = timedelta(minutes=10)
EVERY = 1.0
#: 終わる時に、見つけた物の写しが済むのを待つ長さ
GRACE = 1.5
_SUFFIX = ".png"
_SUBFOLDERS = ("Screenshots", "スクリーンショット")
_FOLDERID_PICTURES = uuid.UUID("33E28130-4E1E-4676-835A-98395C3BC3BB")
_KF_DONT_VERIFY, _KF_DEFAULT_PATH = 0x4000, 0x0400


# ------------------------------------------------------------ 保存先
def default_folders() -> list[Path]:
    """OS の保存先の候補。あるかどうかは見ない。"""
    if sys.platform == "darwin":
        return _mac_folders()
    if sys.platform == "win32":
        # OneDrive などへ移された先と、移す前の場所
        bases = [_known_folder(_FOLDERID_PICTURES, f) for f in (_KF_DONT_VERIFY, _KF_DONT_VERIFY | _KF_DEFAULT_PATH)]
    else:
        bases = [_ask("xdg-user-dir", "PICTURES")]
    return [Path(b) / s for b in dict.fromkeys(filter(None, bases)) for s in _SUBFOLDERS]


def _known_folder(folder: uuid.UUID, flags: int) -> str:
    import ctypes

    out = ctypes.c_wchar_p()
    failed = ctypes.windll.shell32.SHGetKnownFolderPath(folder.bytes_le, flags, None, ctypes.byref(out))
    try:
        if failed:
            logger.warning("Windows did not tell the Pictures folder (0x%08X)", failed & 0xFFFFFFFF)
        return out.value or ""
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def _mac_folders() -> list[Path]:
    """macOS は保存先の直下に置く。決めていなければデスクトップ。"""
    place = _ask("defaults", "read", "com.apple.screencapture", "location")
    if place and not place.startswith("~"):
        return [Path(place)]
    desktop = _ask("osascript", "-e", "POSIX path of (path to desktop folder)")
    if not desktop:
        return []
    return [Path(desktop).parent / place[1:].lstrip("/") if place else Path(desktop)]


def _ask(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not run %s (%s)", command[0], exc)
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


# ------------------------------------------------------------ 取り込んだ物の記録
class Record:
    """どこまで取り込んだか。`since` は、人が見張りを始めた・設定を変えた時刻。それより前の物は取り込まない。"""

    def __init__(self, data_dir: Callable[[], Path]) -> None:
        self._data_dir = data_dir
        self._since: datetime | None = None
        self._taken: dict[str, datetime] = {}

    def load(self) -> None:
        path = self._data_dir() / FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            since = data["since"] and datetime.fromisoformat(data["since"]).astimezone()
            taken = {str(k): datetime.fromisoformat(v).astimezone() for k, v in data["taken"].items()}
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            logger.warning("Ignoring the unreadable %s (%s)", path, exc)
            return
        self._since, self._taken = since or None, taken

    def _save(self) -> None:
        now = datetime.now().astimezone()
        self._taken = {k: v for k, v in self._taken.items() if v > now - WINDOW}
        try:
            write_json(self._data_dir() / FILE, {
                "since": self._since and self._since.isoformat(),
                "taken": {k: v.isoformat() for k, v in self._taken.items()},
            })
        except OSError as exc:
            logger.warning("Could not save %s (%s); recent screenshots may come in twice after a restart", FILE, exc)

    def start_over(self) -> None:
        """今より前の物は取り込まない。"""
        self._since = datetime.now().astimezone()
        self._save()

    def floor(self) -> datetime:
        start = datetime.now().astimezone() - WINDOW
        return max(start, self._since) if self._since else start

    def add(self, path: Path) -> None:
        self._taken[str(path)] = datetime.now().astimezone()
        self._save()

    def __contains__(self, path: Path) -> bool:
        return str(path) in self._taken


# ------------------------------------------------------------ 見張り
class Watcher:
    """`take(path)` は 1 枚を取り込み、取り込めたかを返す。"""

    def __init__(self, data_dir: Callable[[], Path], take: Callable[[Path], Awaitable[bool]]) -> None:
        self._take = take
        self._record = Record(data_dir)
        self._loop: asyncio.Task[None] | None = None
        self._arriving: set[asyncio.Task[None]] = set()

    @property
    def running(self) -> bool:
        return self._loop is not None

    def start(self, folders: list[Path], *, start_over: bool = False) -> None:
        self.stop()
        self._record.load()
        if start_over:
            self._record.start_over()
        self._loop = asyncio.create_task(self._watch(folders))
        logger.info("Watching for screenshots in %s", "、".join(map(str, folders)))

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            self._loop = None

    async def finish(self) -> None:
        """止めて、見つけてある物が取り込まれるのを少し待つ。間に合わない物は、次の起動が拾い直す。"""
        self.stop()
        if self._arriving:
            _done, late = await asyncio.wait(self._arriving, timeout=GRACE)
            for task in late:
                task.cancel()

    async def _watch(self, folders: list[Path]) -> None:
        floor = self._record.floor()
        seen: dict[Path, set[str]] = {}
        while True:
            try:
                for path in await asyncio.to_thread(self._look, folders, seen, floor):
                    task = asyncio.create_task(self._arrive(path))
                    self._arriving.add(task)
                    task.add_done_callback(self._arriving.discard)
            except Exception:
                logger.exception("Could not look for screenshots; trying again")
            await asyncio.sleep(EVERY)

    def _look(self, folders: list[Path], seen: dict[Path, set[str]], floor: datetime) -> list[Path]:
        new = []
        for folder in folders:
            try:
                with os.scandir(folder) as entries:
                    found = {e.name: e.stat().st_mtime for e in entries if e.name.lower().endswith(_SUFFIX) and e.is_file()}
            except OSError:
                continue  # まだ無いフォルダーは、最初の 1 枚で出来る
            first = folder not in seen
            names = seen.setdefault(folder, set())
            for name in found.keys() - names:
                path = folder / name
                if not first or (found[name] > floor.timestamp() and path not in self._record):
                    new.append((found[name], path))
            names.update(found)
        return [path for _mtime, path in sorted(new)]

    async def _arrive(self, path: Path) -> None:
        try:
            if await self._take(path):
                self._record.add(path)
        except Exception:
            logger.exception("Could not take in the screenshot %s", path)
