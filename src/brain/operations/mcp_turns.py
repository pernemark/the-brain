"""The turns of a client's requests (``docs/work/M13-17.md``, amendment 8).

What the console works out of the settings of a source holds its one event loop, and a person at the
page waits meanwhile. So of the requests that tools make of the routes one works at a time, in the
order in which they came, and the next begins after a pause as long as the last one took: a
person's request goes on in the gaps. The emergency stop has no turn (``mcp_limits.Limits.stop``),
nor has anything that comes from the page.

``list_gaps`` has turns of its own beside those of the others: it can read for two minutes, and the
event loop is hardly at work meanwhile.

Nobody begins out of turn: clients in a loop would all have waited too long again and again, and
then work side by side. A request that hangs at a lock ends by the time limit of its statement.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Final

from brain.operations.mcp_limits import RateLimited

LONGEST_PAUSE: Final = 1.0


class Turns:
    """Built once per app. ``longest``: the seconds that one waits at most."""

    def __init__(
        self,
        longest: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._longest = longest
        self._clock = clock
        self._sleep = sleep
        self._line = asyncio.Lock()  # in the order in which they came
        self._not_before = clock()

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        """Around one request; :class:`RateLimited` when its turn did not come in time, and then
        nothing was done. However it ends, the next one may begin after the pause."""
        try:
            async with asyncio.timeout(self._longest):
                await self._line.acquire()
                try:
                    while (pause := self._not_before - self._clock()) > 0:
                        await self._sleep(pause)
                except BaseException:
                    self._line.release()
                    raise
        except TimeoutError:
            raise RateLimited(1) from None
        began = self._clock()
        try:
            yield
        finally:
            ended = self._clock()
            self._not_before = ended + min(ended - began, LONGEST_PAUSE)
            self._line.release()
