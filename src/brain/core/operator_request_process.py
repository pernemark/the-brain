"""What each process that carries out requests of an operator has around the loop
(``docs/work/M13-22.md``, the amendment, point 1): a connection for one transaction, the thread
that reads secret files, and an end that has a bound.

Whatever reads a secret file is built in a thread of its own, one at a time
(``brain.core.single_thread``), so a secrets volume that hangs holds the loop and not the process;
the loop's own limits end the wait.

The process does not know which names may operate the platform. It looks that the one in whose name
something is done is an enabled identity.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg

from brain.config import Settings
from brain.core import service_identities
from brain.core.db import connection_kwargs
from brain.core.operator_request_loop import CarryOut, RequestLoop
from brain.core.single_thread import SingleThread


@dataclass(frozen=True)
class Own:
    """What the actions have: the settings, and the one thread that reads secret files."""

    settings: Settings
    files: SingleThread = field(default_factory=lambda: SingleThread("operator-request-secrets"))


@contextlib.asynccontextmanager
async def connected(own: Own) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """A connection that is closed afterwards, and with it whatever lock its session has."""
    settings = await own.files.run(lambda: connection_kwargs(own.settings))
    conn = await psycopg.AsyncConnection.connect(**settings, autocommit=True)
    try:
        async with conn:
            yield conn
    finally:
        await conn.close()  # also when a cancellation cut the end of the block above


async def run(
    own: Own,
    performer: str,
    stop: asyncio.Event,
    *,
    carry_out: CarryOut,
    stop_seconds: float,
    crashed: Callable[[BaseException], None],
) -> bool:
    """Carry out what is asked of ``performer`` until ``stop`` is set, which cancels it. It has
    ``stop_seconds`` then. Whether it had ended by then: if not, it is left behind. The loop ends
    by itself only at a stop; an error of it is a mistake in it, does not come out, and is given to
    ``crashed``."""

    def loop_ended(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            crashed(error)

    loop = RequestLoop(
        performer,
        connect=lambda: connected(own),
        carry_out=carry_out,
        may_act=service_identities.is_enabled,
        stop=stop,
    )
    task = asyncio.create_task(loop.run())
    task.add_done_callback(loop_ended)
    try:
        await stop.wait()
        ended, _ = await asyncio.wait({task}, timeout=stop_seconds)
        return bool(ended)
    finally:
        task.cancel()
