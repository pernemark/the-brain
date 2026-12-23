"""At most this many searches of one process hold a pooled connection at once (M10-13).

A search waits for its engines while its run holds a connection, so slow engines would otherwise
let searches take the whole pool from every other read. A search over the bound waits for a slot,
first come first served, holding no connection, and is refused after :attr:`SearchBound.wait`
seconds. One per app (``create_app``); it keeps nothing of a caller.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class SearchesBusy(Exception):
    """No slot came free in time. Fixed text."""


class SearchBound:
    def __init__(self, slots: int, wait: float) -> None:
        self.wait = wait
        self._slots = asyncio.Semaphore(slots)

    def __repr__(self) -> str:
        return "<SearchBound>"

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Hold one slot for the body; :class:`SearchesBusy` when none came free in time."""
        acquired = False
        try:
            async with asyncio.timeout(self.wait):
                acquired = await self._slots.acquire()
        except TimeoutError:
            pass
        if not acquired:  # raised outside the handler: it chains no exception
            raise SearchesBusy("too many searches are running")
        try:
            yield
        finally:
            self._slots.release()
