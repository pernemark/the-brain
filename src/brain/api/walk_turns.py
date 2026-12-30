"""One walk at a time for a caller, and answers that leave at a fixed step of time
(``docs/work/M10-21.md`` decisions 1 and 3 to 6).

A walk's time grows a little with what the caller may not see, so it must not reach him. An answer
is sent at the first whole multiple of :data:`STEP` after it is ready, counted from when its turn
began. The turns of one caller follow each other in the order in which they came, and the next
begins at the step at which the one before it ends. So the n-th answer of a burst leaves at the
n-th step, whatever is hidden. Another caller does not wait.

The turns are kept in the process, as the rate limit is. A caller without a request is not kept.
Nothing is logged, and no refusal says why.
"""

from __future__ import annotations

import asyncio
import math
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Hashable
from contextlib import asynccontextmanager
from typing import Any, Final, Protocol

from starlette.types import Receive

STEP: Final = 0.25
"""Seconds. One value for every caller, item, depth and limit, and no setting: an operator could
only make it wrong. The figures behind it are in ``docs/status.md`` (M10-21)."""
_EARLY: Final = 0.002
"""Seconds by which :class:`ExactTimer` wakes before its time; more than the loop's rounding."""
_GRAIN: Final = 1e-9  # so that a time of exactly one step is not two by rounding


class TurnBusy(Exception):
    """The turn did not come in time. Fixed text."""


class ClientLeft(Exception):
    """The client left while it waited for its turn. Fixed text."""


class Alarm(Protocol):
    """What :meth:`Timer.call_at` gives back."""

    def cancel(self) -> object: ...


class Timer(Protocol):
    """The part of an event loop that the turns use."""

    def time(self) -> float: ...

    def call_at(self, when: float, callback: Callable[..., object], *args: Any) -> Alarm: ...


class ExactTimer:
    """The running loop's clock, with a wake-up whose lateness does not depend on when the work
    ended (decision 1).

    The loop rounds a wait up to a whole millisecond, so ``loop.call_at`` rings up to that much
    late, by the fraction at which the wait began: the time of an answer would still tell how long
    its work took. So a task sleeps to :data:`_EARLY` before the time and then lets the loop turn
    until the time is there. It keeps nothing. The task needs no holder: a sleeping task is held by
    the loop's timer and a yielding one by its ready queue."""

    def time(self) -> float:
        return asyncio.get_running_loop().time()

    def call_at(
        self, when: float, callback: Callable[..., object], *args: Any
    ) -> asyncio.Task[None]:
        """``callback(*args)`` at ``when`` and never before; cancel the task to drop it."""

        async def ring() -> None:
            await asyncio.sleep(when - _EARLY - self.time())
            while self.time() < when:
                await asyncio.sleep(0)
            callback(*args)

        return asyncio.get_running_loop().create_task(ring())


Left = Callable[[], Awaitable[None]]
"""Returns when the client has left."""


def left_of(receive: Receive) -> Left:
    """:data:`Left` for a request without a body, from its ``receive``."""

    async def left() -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    return left


async def _ended(leaving: asyncio.Future[None]) -> None:
    """End the question to the client, so that no task and no unread error is left."""
    leaving.cancel()
    await asyncio.wait({leaving})
    if not leaving.cancelled():
        leaving.exception()


class Turns:
    """One for each app."""

    def __init__(self, step: float = STEP, timer: Callable[[], Timer] = ExactTimer) -> None:
        self._step = step
        self._timer = timer
        # The callers that have a turn, and for each those that wait for one.
        self._lines: dict[Hashable, deque[asyncio.Future[float]]] = {}

    def __repr__(self) -> str:
        return "<Turns>"

    def _steps(self, seconds: float) -> float:
        """The first whole multiple of the step that is not before ``seconds``; one at least."""
        return self._step * max(1, math.ceil(seconds / self._step - _GRAIN))

    @asynccontextmanager
    async def turn(self, caller: Hashable, longest: float, left: Left) -> AsyncIterator[None]:
        """``caller``'s turn around the body, which ends at a step: the body's end and also its
        error wait for it. A client that leaves ends the wait, not the turn before its step.

        :class:`TurnBusy`, at a step, when the turn has not come after ``longest`` seconds;
        :class:`ClientLeft` when the client leaves before it."""
        began = await self._come(caller, longest, left)
        due: float | None = None

        def reckon() -> float:
            return began + self._steps(self._timer().time() - began)

        try:
            try:
                yield
            except Exception:
                due = reckon()
                await self._until(due, left)
                raise
            due = reckon()
            await self._until(due, left)
        finally:
            self._pass_on_at(caller, reckon() if due is None else due)

    async def _come(self, caller: Hashable, longest: float, left: Left) -> float:
        """Wait for the turn; when it began."""
        timer = self._timer()
        arrived = timer.time()
        line = self._lines.get(caller)
        if line is None:
            self._lines[caller] = deque()
            return arrived
        turn: asyncio.Future[float] = asyncio.get_running_loop().create_future()

        def too_long() -> None:
            if not turn.done():
                turn.set_exception(TurnBusy("too many requests of this caller"))

        line.append(turn)
        limit = timer.call_at(arrived + self._steps(longest), too_long)
        leaving = asyncio.ensure_future(left())
        taken = False
        try:
            while not turn.done():
                waiting: set[asyncio.Future[Any]] = {turn}
                if not leaving.done():
                    waiting.add(leaving)
                await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                # A failed question says nothing about the client.
                if leaving.done() and leaving.exception() is None:
                    raise ClientLeft("the client left")
            began = turn.result()
            taken = True
            return began
        finally:
            limit.cancel()
            if not taken:
                self._drop(caller, turn)
            await _ended(leaving)

    def _drop(self, caller: Hashable, turn: asyncio.Future[float]) -> None:
        """Take out of the line who does not take its turn, and pass on one it was given."""
        if turn.done() and not turn.cancelled() and turn.exception() is None:
            self._pass_on(caller, turn.result())
            return
        turn.cancel()
        line = self._lines.get(caller)
        if line is not None and turn in line:
            line.remove(turn)

    async def _until(self, due: float, left: Left) -> None:
        """Return at ``due``, or as soon as the client has left."""
        reached: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def reach() -> None:
            if not reached.done():
                reached.set_result(None)

        alarm = self._timer().call_at(due, reach)
        leaving = asyncio.ensure_future(left())
        try:
            await asyncio.wait({reached, leaving}, return_when=asyncio.FIRST_COMPLETED)
            if not reached.done() and leaving.exception() is not None:
                await reached
        finally:
            alarm.cancel()
            await _ended(leaving)

    def _pass_on_at(self, caller: Hashable, due: float) -> None:
        """End the turn at ``due``, also when nobody waits there any more."""
        timer = self._timer()
        if timer.time() >= due:
            self._pass_on(caller, due)
        else:
            timer.call_at(due, self._pass_on, caller, due)

    def _pass_on(self, caller: Hashable, began: float) -> None:
        """Give the turn that begins at ``began`` to the next in line, or forget the caller."""
        line = self._lines.get(caller)
        if line is None:
            return
        while line:
            turn = line.popleft()
            if not turn.done():
                turn.set_result(began)
                return
        del self._lines[caller]
