"""Two holders of one lock at work at once (M12-63): the session of the first ends between two of
its steps, the second takes the lock and works, and then the first goes on.

A second holder that waited for the first would run into :data:`AT_WORK`, which is shorter than
every wait for a lock in the platform, or be refused: its test is red then, never slow and green.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any, Final

import psycopg

Awaited = Callable[..., Awaitable[Any]]

AT_WORK: Final = 20.0
"""Seconds that each part of a test may take. The shortest wait for a lock is 30."""

ADVISORY: Final = "l.locktype = 'advisory'"
CHECKPOINT_ROW: Final = "l.relation = 'sync_checkpoints'::regclass AND l.mode = 'RowShareLock'"
"""``FOR UPDATE`` on the row; the row's own lock is not in ``pg_locks``."""


def advisory(key: int) -> str:
    """The advisory lock of ``key``, for a holder whose other sessions hold locks too."""
    whole = "(l.classid::bigint << 32) | l.objid::bigint"
    return f"{ADVISORY} AND l.objsubid = 1 AND ({whole}) = {key}"


_HOLDERS = (
    "SELECT DISTINCT l.pid FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
    "WHERE d.datname = current_database() AND l.granted AND l.pid <> pg_backend_pid() AND "
)


class Gate:
    """Holds the first caller until :meth:`release`; every later one passes."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self._go = asyncio.Event()

    async def __call__(self, *_: object) -> None:
        if not self.reached.is_set():
            self.reached.set()
            await self._go.wait()

    def release(self) -> None:
        self._go.set()

    def before(self, real: Awaited) -> Awaited:
        """``real``, its first call held before it starts."""

        async def held(*given: Any, **named: Any) -> Any:
            await self()
            return await real(*given, **named)

        return held

    def after(self, real: Awaited) -> Awaited:
        """``real``, its first call held when it is done."""

        async def held(*given: Any, **named: Any) -> Any:
            found = await real(*given, **named)
            await self()
            return found

        return held


async def end_session(url: str, lock: str) -> None:
    """End the one session that holds ``lock``, and wait until the server has given it back."""
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:

        async def holders() -> list[int]:
            cursor = await conn.execute((_HOLDERS + lock).encode())
            return [row[0] for row in await cursor.fetchall()]

        found = await holders()
        assert len(found) == 1, "one session holds the lock"
        await conn.execute("SELECT pg_terminate_backend(%s)", (found[0],))
        async with asyncio.timeout(AT_WORK):
            while await holders():
                await asyncio.sleep(0.01)


@asynccontextmanager
async def lost_lock(
    url: str, lock: str, first: Coroutine[Any, Any, Any], gate: Gate
) -> AsyncIterator[asyncio.Task[Any]]:
    """Inside the block ``first`` stands at ``gate`` and its session is gone, which it does not
    know. After the block it has ended; its outcome is the task's."""
    task = asyncio.create_task(first)
    try:
        reached = asyncio.create_task(gate.reached.wait())
        await asyncio.wait({task, reached}, timeout=AT_WORK, return_when=asyncio.FIRST_COMPLETED)
        reached.cancel()
        assert gate.reached.is_set(), "the first did not come to its gate"
        await end_session(url, lock)
        async with asyncio.timeout(AT_WORK):
            yield task
        assert not task.done(), "the first ended before the second had worked"
        gate.release()
        await asyncio.wait({task}, timeout=AT_WORK)
        assert task.done(), "the first did not end"
    finally:
        gate.release()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
