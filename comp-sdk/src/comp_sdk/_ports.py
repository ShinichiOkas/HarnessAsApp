"""Clock and event pulse primitives shared across whiteboard components."""
from __future__ import annotations

import asyncio
import time
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Time abstraction so tests can substitute deterministic clocks."""

    def now(self) -> float: ...

    def monotonic(self) -> float: ...

    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """Default wall/monotonic clock backed by `time` and `asyncio.sleep`."""

    def now(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


SYSTEM_CLOCK = SystemClock()


class Pulse:
    """Monotonic change counter + async wakeup signal for long-polling (`read` / `listen`)."""

    def __init__(self) -> None:
        self._count = 0
        self._event: asyncio.Event | None = None

    @property
    def count(self) -> int:
        return self._count

    def bump(self) -> None:
        self._count += 1
        ev, self._event = self._event, None
        if ev is not None:
            ev.set()

    async def wait(self, since: int, timeout: float) -> int:
        if self._count != since or timeout <= 0:
            return self._count
        if self._event is None:
            self._event = asyncio.Event()
        ev = self._event
        try:
            await asyncio.wait_for(ev.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self._count
