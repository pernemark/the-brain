"""Turns for the event loop while the connector goes through addresses (``docs/work/M12-77.md``).

A pass can go through thousands of addresses without a request between two of them, and the rules
for one can cost some milliseconds. The worker's leases and its other jobs live on the same event
loop. So each loop over addresses calls ``await turns.give()`` at the head of an entry, before
anything of the entry is counted, charged or loaded: as soon as 50 ms have gone, the event loop gets
one turn. By time and not by a count, since one address can cost a hundred times another.

The time is counted from when the loop comes back from the last turn: what others did in it is no
work of this connector. One ``Turns`` serves a whole pass, and its clock goes on during a request,
so a turn directly after one is possible. It is not the clock of the pass, which tests place.
"""

from __future__ import annotations

import asyncio
from time import monotonic

TURN_SECONDS = 0.05


class Turns:
    """When the event loop is due its next turn."""

    def __init__(self) -> None:
        self._due = monotonic() + TURN_SECONDS

    async def give(self) -> None:
        """One turn for the event loop, if it is due. A cancellation arrives here."""
        if monotonic() >= self._due:
            await asyncio.sleep(0)
            self._due = monotonic() + TURN_SECONDS
