"""At most this many runs of one operation hold a pooled connection at once (M10-13).

A run that waits for another service (``search`` for its engines) holds its connection meanwhile, so
a slow service would otherwise let that operation take the whole pool from every other read. A run
over the bound waits for a slot, first come first served, holding no connection, and is refused
after :attr:`HoldBound.wait` seconds. One per operation and app (``create_app``); it keeps nothing
of a caller.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class SlotsBusy(Exception):
    """No slot came free in time. Fixed text."""


class HoldBound:
    def __init__(self, slots: int, wait: float) -> None:
        self.wait = wait
        self._slots = asyncio.Semaphore(slots)

    def __repr__(self) -> str:
        return "<HoldBound>"

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Hold one slot for the body; :class:`SlotsBusy` when none came free in time."""
        acquired = False
        try:
            async with asyncio.timeout(self.wait):
                acquired = await self._slots.acquire()
        except TimeoutError:
            pass
        if not acquired:  # raised outside the handler: it chains no exception
            raise SlotsBusy("too many runs of this operation")
        try:
            yield
        finally:
            self._slots.release()
