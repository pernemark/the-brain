"""Helpers for the job queue tests: an injected clock, a heartbeat ticker and row snapshots."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

AConn = psycopg.AsyncConnection[Any]
T0 = datetime(2030, 1, 1, 12, 0, 0, tzinfo=UTC)
LEAK = "LEAK-CANARY-7f3a"


class FakeClock:
    """The injected clock: exactly a UTC ``datetime`` that moves only when the test says so."""

    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


class Ticker:
    """A ``sleep`` for the worker's heartbeats: each wait ends only when the test calls ``tick``."""

    def __init__(self) -> None:
        self.requested: list[float] = []
        self._ticks: asyncio.Queue[None] = asyncio.Queue()
        self._changed = asyncio.Condition()

    async def __call__(self, seconds: float) -> None:
        async with self._changed:
            self.requested.append(seconds)
            self._changed.notify_all()
        await self._ticks.get()

    def tick(self) -> None:
        self._ticks.put_nowait(None)

    async def waits(self, count: int) -> None:
        """Return once the heartbeat has asked to sleep ``count`` times (a beat is written)."""
        async with self._changed:
            await asyncio.wait_for(self._changed.wait_for(lambda: len(self.requested) >= count), 10)


def unique_kind(label: str = "k") -> str:
    return f"{label}-{uuid4()}"


async def snapshot(conn: AConn, job_id: UUID) -> tuple[Any, ...]:
    """Every column of a job's row, to prove that a refused call changed nothing."""
    cursor = await conn.execute(b"SELECT * FROM jobs WHERE id = %s", (job_id,))
    row = await cursor.fetchone()
    assert row is not None
    return tuple(row)


async def scalar(conn: AConn, query: str, *params: Any) -> Any:
    cursor = await conn.execute(query.encode(), params)
    row = await cursor.fetchone()
    assert row is not None
    return row[0]
