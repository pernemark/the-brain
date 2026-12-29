"""A clock and a sleep that a test moves by hand, for ``brain.api.walk_turns`` (M10-21)."""

from __future__ import annotations

import asyncio
import heapq
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count
from typing import Any


@dataclass(order=True)
class Alarm:
    when: float
    order: int
    callback: Callable[..., object] = field(compare=False)
    args: tuple[Any, ...] = field(compare=False)
    cancelled: bool = field(default=False, compare=False)

    def cancel(self) -> None:
        self.cancelled = True


async def settle() -> None:
    """Let every task that can run without input and output run."""
    for _ in range(50):
        await asyncio.sleep(0)


class ManualClock:
    """``brain.api.walk_turns.Timer``; time moves only in :meth:`move_to`."""

    def __init__(self) -> None:
        self.now = 0.0
        self._alarms: list[Alarm] = []
        self._order = count()

    def time(self) -> float:
        return self.now

    def call_at(self, when: float, callback: Callable[..., object], *args: Any) -> Any:
        alarm = Alarm(when, next(self._order), callback, args)
        heapq.heappush(self._alarms, alarm)
        return alarm

    @property
    def waiting(self) -> int:
        return sum(not alarm.cancelled for alarm in self._alarms)

    async def move_to(self, when: float) -> None:
        await settle()
        while self._alarms and self._alarms[0].when <= when + 1e-9:
            alarm = heapq.heappop(self._alarms)
            if not alarm.cancelled:
                self.now = max(self.now, alarm.when)
                alarm.callback(*alarm.args)
                await settle()
        self.now = when
        await settle()

    async def sleep(self, seconds: float) -> None:
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.call_at(self.now + seconds, done.set_result, None)
        await done
