"""Database work whose caller may leave before it has ended (``docs/work/M13-20.md``, the amendment
of 2026-12-25 on clients that leave).

The caller of a transaction can be a cancel scope that ends because its client has gone, and such a
scope cancels again at every ``await``. That cuts psycopg's own cancel request: the connection is
closed, and the statement works on in the server until its ``statement_timeout``, while whatever
bounded it is free. So:

- :class:`OwnTasks` runs the work in a task of its own, which no scope reaches. When the caller is
  cancelled the task is cancelled once, and the caller goes on only when it has ended. What the
  caller holds is not free before that. After :data:`LEFT` seconds the task is cancelled again, and
  then every :data:`STEP`, for a server that does not answer.
- :class:`LostStatements` counts statements that the server may still work on: a connection was
  closed without the server's word, whatever the cause. Whoever ran the transaction reports it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from typing import Any, Final

import anyio

LEFT: Final = 5.0
"""How long the work may take to end after its first cancellation: what psycopg gives its cancel
request. This and the others are read at call time, so a test can shorten them."""
STEP: Final = 1.0
MARGIN: Final = 1.0
END_SECONDS: Final = 1.0
"""How long :meth:`OwnTasks.ended` waits. The console's process has a few seconds for its whole end
(``brain.worker.console``)."""


class OwnTasks:
    """Built once per app. Holds the tasks whose caller has left."""

    def __init__(self) -> None:
        self._left: set[asyncio.Task[Any]] = set()

    def __repr__(self) -> str:
        return "<OwnTasks>"

    async def run[T](self, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """What ``work`` gives or raises. A cancellation of the caller comes out of here only when
        ``work`` has ended, however often the caller is cancelled."""
        task = asyncio.create_task(work())
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            await self._end(task)
            raise
        return task.result()

    async def _end(self, task: asyncio.Task[Any]) -> None:
        self._left.add(task)
        task.add_done_callback(self._left.discard)
        patience = LEFT
        # The shield keeps the scope's cancellations out: without it they come at every turn of
        # the event loop. A plain cancellation passes it, and is waited out.
        with anyio.CancelScope(shield=True):
            while not task.done():
                task.cancel()
                await _wait(task, patience)
                patience = STEP
        if not task.cancelled():
            task.exception()  # looked at, so that the event loop does not log it with its text

    async def ended(self) -> None:
        """At the end of the app, before the pool closes: wait for the work whose caller has left,
        :data:`END_SECONDS` at most. It is cancelled already. Work whose caller still waits is not
        touched: the app's caller let it go on."""
        if self._left:
            await asyncio.wait(set(self._left), timeout=END_SECONDS)


async def _wait(task: asyncio.Task[Any], seconds: float) -> None:
    """Until ``task`` has ended or ``seconds`` are over; a cancellation of the caller does not end
    the wait. Each is one that somebody made: none repeats itself."""
    loop = asyncio.get_running_loop()
    until = loop.time() + seconds
    while not task.done() and (left := until - loop.time()) > 0:
        try:
            await asyncio.wait({task}, timeout=left)
        except asyncio.CancelledError:
            continue


class LostStatements:
    """How many statements the server may still work on without a connection of ours. Only its
    ``statement_timeout`` ends such a one, so each counts for that long from its loss on, and
    :data:`MARGIN`. Nothing waits for it, and nothing has to end it."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: list[tuple[float, int]] = []

    def __repr__(self) -> str:
        return "<LostStatements>"

    def _now(self) -> list[tuple[float, int]]:
        now = self._clock()
        self._until = [each for each in self._until if now < each[0]]
        return self._until

    def add(self, seconds: int) -> None:
        """One was lost now. ``seconds`` is its ``statement_timeout``."""
        self._now().append((self._clock() + seconds + MARGIN, seconds))

    def count(self, over: int = 0) -> int:
        """How many there are now with a ``statement_timeout`` over ``over`` seconds."""
        return sum(seconds > over for _, seconds in self._now())
