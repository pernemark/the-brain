"""How often the tools of the operator MCP server may be called (``docs/work/M13-15.md`` decision
9, ``docs/work/M13-17.md`` decision 5): constants for the endpoint as a whole, not for a client. The
console's own routes, which have a listener of their own, are not counted and not held back.

- :meth:`Limits.call` is around every call but those of ``disable_source``. A statement that such a
  call left in the server (``brain.core.own_task``) takes one of the places at once until it ended.
- :meth:`Limits.write` is around every other call that writes. The place of an added source is given
  back only when nothing was added: nobody knows what an unknown outcome left.
- :meth:`Limits.stop` is around ``disable_source``, the emergency stop, which none of the others
  holds back. It has a bound of its own, so that a loop over sources does not take the console's
  connections: one call for each source, two at a time over all, and a few that wait their turn.

Counted in the memory of the one console process, so they begin anew with it. What a client can
leave in the catalog has bounds in the database (``draft_bounds``).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Final

from brain.operations.mcp_limits_calc import Window

CALLS_A_MINUTE: Final = 120
AT_ONCE: Final = 4
WRITES_A_MINUTE: Final = 10
ADDED_AN_HOUR: Final = 30
STOPS_AT_ONCE: Final = 2
STOPS_WAITING: Final = 10
"""Two that run and these leave four of the places of the edge (``mcp_edge.AT_ONCE``) to others."""
MINUTE: Final = 60.0
HOUR: Final = 3600.0
LOOK_AGAIN: Final = 0.2
"""How often the first that waits looks whether a lost statement has ended: nothing tells it."""


class RateLimited(Exception):
    """The call is over a limit; ``seconds`` to wait, at least one. Fixed text."""

    def __init__(self, seconds: int) -> None:
        super().__init__("too many tool calls")
        self.seconds = seconds


class Written:
    """What became of one write, told by whoever makes it. Until then nobody knows."""

    nothing = False


class Limits:
    """Built once per app. Holds times, counts and the ids of the sources that are switched off
    right now. ``lost`` and ``lost_stops`` count the statements left in the server."""

    def __init__(
        self,
        lost: Callable[[], int],
        lost_stops: Callable[[], int],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lost = lost
        self._lost_stops = lost_stops
        self._clock = clock
        self._calls = Window(CALLS_A_MINUTE, MINUTE)
        self._writes = Window(WRITES_A_MINUTE, MINUTE)
        self._added = Window(ADDED_AN_HOUR, HOUR)
        self._running = 0
        self._stopping: set[str] = set()
        self._stops_running = 0
        self._waiting: deque[asyncio.Event] = deque()

    @contextmanager
    def call(self) -> Iterator[None]:
        """Around one call; :class:`RateLimited` when it is over a limit. Such a call counts for
        neither: a client that waits as it was told is let in."""
        now = self._clock()
        if seconds := self._calls.wait(now):
            raise RateLimited(seconds)
        if self._running + self._lost() >= AT_ONCE:
            raise RateLimited(1)
        self._calls.take(now)
        self._running += 1
        try:
            yield
        finally:
            self._running -= 1

    @contextmanager
    def write(self, *, adds: bool) -> Iterator[Written]:
        """Around the request of one write, which ``adds`` a source or not. The caller says when
        nothing was added; whatever else happens, a cancellation too, keeps the place."""
        now = self._clock()
        if seconds := max(self._writes.wait(now), self._added.wait(now) if adds else 0):
            raise RateLimited(seconds)
        self._writes.take(now)
        place = self._added.take(now) if adds else None
        written = Written()
        yield written
        if written.nothing:
            self._added.give_back(place)

    @asynccontextmanager
    async def stop(self, source: str) -> AsyncIterator[None]:
        """Around the request that switches ``source`` off."""
        if source in self._stopping:
            raise RateLimited(1)
        if self._waiting or not self._stop_is_free():
            if len(self._waiting) >= STOPS_WAITING:
                raise RateLimited(1)
            self._stopping.add(source)
            try:
                await self._turn()
            except BaseException:
                self._stopping.discard(source)
                raise
        self._stopping.add(source)
        self._stops_running += 1
        try:
            yield
        finally:
            self._stops_running -= 1
            self._stopping.discard(source)
            self._next()

    def _stop_is_free(self) -> bool:
        return self._stops_running + self._lost_stops() < STOPS_AT_ONCE

    def _next(self) -> None:
        if self._waiting:
            self._waiting[0].set()

    async def _turn(self) -> None:
        """Until this call is the first that waits and a place is free. Nothing is awaited between
        that and the line that takes the place."""
        mine = asyncio.Event()
        self._waiting.append(mine)
        try:
            while self._waiting[0] is not mine or not self._stop_is_free():
                mine.clear()
                try:
                    async with asyncio.timeout(LOOK_AGAIN if self._waiting[0] is mine else None):
                        await mine.wait()
                except TimeoutError:
                    continue
        finally:
            self._waiting.remove(mine)
            self._next()  # the one behind may have a place too, or its turn has come
