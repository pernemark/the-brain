"""Waiting for a limited time, or for the first of several things, without waiting for what is given
up (``docs/work/M13-21.md`` decision 1; the operator requests' loop is built on it)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


class Waits:
    """The time is that of ``sleep``, so a test can move it."""

    def __init__(self, sleep: Callable[[float], Awaitable[object]] = asyncio.sleep) -> None:
        self._sleep = sleep
        self._left: set[asyncio.Future[Any]] = set()

    async def within[T](self, seconds: float, work: Awaitable[T]) -> T:
        """What ``work`` gives, or ``TimeoutError``."""
        task = asyncio.ensure_future(work)
        try:
            await self.first(asyncio.wait({task}), self._sleep(seconds))
            if not task.done() or task.cancelled():
                raise TimeoutError
            return task.result()
        finally:
            self.drop(task)

    async def first(self, *waits: Awaitable[object]) -> None:
        """Until one of these has ended. The others are cancelled."""
        tasks = [asyncio.ensure_future(wait) for wait in waits]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.drop(*tasks)

    def drop(self, *tasks: asyncio.Future[Any]) -> None:
        """Cancel those that still run, without waiting for them. What they raise is looked at, so
        that the event loop does not log it with its text."""
        for task in tasks:
            self._left.add(task)
            task.add_done_callback(self._look)
            task.cancel()

    def _look(self, task: asyncio.Future[Any]) -> None:
        self._left.discard(task)
        if not task.cancelled():
            task.exception()
