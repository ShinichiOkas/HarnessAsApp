"""Noticing that somebody outside the app changed an artifact file (a `.pptx`, a workbook, ...).

The document files of the home are merged by `_home`. This is for the files an app keeps beside its board:
it remembers how each file looked when the app last read it, leaves the app's own writes out, and tries
again later while a file is busy or half-written.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass

_Stamp = tuple[int, int]
_Path = str | os.PathLike[str]

FOLLOW_EVERY = 2.0
_RETRY_MAX_ROUNDS = 30


@dataclass(frozen=True)
class FileLook:
    """How a file looked at one moment. `stamp` is None if it was not there."""

    path: str
    stamp: _Stamp | None


class ArtifactWatch:
    """`app.artifacts`. Safe to use from the event loop and from worker threads."""

    def __init__(self, logger: logging.Logger) -> None:
        self._log = logger
        self._known: dict[str, _Stamp] = {}

    def look(self, path: _Path) -> FileLook:
        """Take this right before reading the file, and pass it to `accept` once the read has worked."""
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return FileLook(os.fspath(path), None)
        return FileLook(os.fspath(path), (st.st_mtime_ns, st.st_size))

    def accept(self, look: FileLook) -> bool:
        """The app now shows the file as it was at `look`. True if somebody else had changed it since the last time."""
        if look.stamp is None:
            return False
        key = _key(look.path)
        before = self._known.get(key)
        self._known[key] = look.stamp
        return before is not None and before != look.stamp

    def changed(self, path: _Path) -> bool:
        """Has somebody else changed the file since the app last read or wrote it? False for a file never read."""
        known = self._known.get(_key(path))
        if known is None:
            return False
        stamp = self.look(path).stamp
        return stamp is not None and stamp != known

    @contextlib.contextmanager
    def writing(self, path: _Path) -> Iterator[None]:
        """Wrap the app's own write to the file: it does not count as an outside change.

        An outside change the app has not read yet stays noticed. If the write raises, nothing is recorded.
        """
        pending = self.changed(path)
        yield
        if not pending:
            self.accept(self.look(path))

    def check(self, path: _Path, read: Callable[[], object], *, busy: bool = False) -> bool:
        """If the file was changed outside, call `read` (which must `accept` its own `look`). True if it was read.

        While `busy`, and if `read` raises because the file is half-written, the change stays noticed for next time.
        """
        if busy or not path or not self.changed(path):
            return False
        try:
            read()
        except Exception as exc:  # noqa: BLE001
            self._not_yet(path, exc)
            return False
        return True

    async def follow(
        self, current: Callable[[], _Path | None], read: Callable[[], Awaitable[object]], *, every: float = FOLLOW_EVERY
    ) -> None:
        """Do what `check` does for the file `current()` names, every `every` seconds until cancelled.

        A file met for the first time is taken as it is. A file that stays unreadable is tried less and less often.
        """
        failed, rounds, wait = FileLook("", None), 0, 0
        while True:
            await asyncio.sleep(every)
            try:
                path = current()
                if not path:
                    continue
                look = self.look(path)
                if _key(path) not in self._known:
                    self.accept(look)
                    continue
                if not self.changed(path):
                    continue
                if look != failed:
                    rounds = wait = 0
                if wait > 0:
                    wait -= 1
                    continue
                try:
                    await read()
                    if self.changed(path) and self.look(path) == look:
                        raise RuntimeError("read, but its content was not accepted")
                except Exception as exc:  # noqa: BLE001
                    self._not_yet(path, exc)
                    failed, rounds = look, rounds + 1
                    wait = min(2**rounds, _RETRY_MAX_ROUNDS) - 1
            except Exception:  # noqa: BLE001
                self._log.exception("artifacts: following failed")

    def _not_yet(self, path: _Path, exc: Exception) -> None:
        self._log.info("%s was changed outside the app but is not readable yet: %r", os.path.basename(path), exc)


def _key(path: _Path) -> str:
    return os.path.normcase(os.path.abspath(path))
