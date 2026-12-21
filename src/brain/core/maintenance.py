"""The maintenance loop (M12-9): the stale-run sweep, then the purge of finished jobs.

``run_once`` is the entry point for tests and later operator tools; ``run`` calls it every
``BRAIN_MAINTENANCE_INTERVAL_SECONDS`` until ``stop_event`` is set. ``engine.serve`` starts it
beside the scheduler and the worker; ``engine.run_worker`` alone does not, so a deployment needs at
least one ``serve`` process (or another process that runs this loop).

Each tick takes its own connection, does the sweep first and the purge second (each in
short transactions of its own, see ``run_sweep`` and ``job_retention``) and closes it: no connection
is held between ticks, and nothing runs inside a job handler. Several processes may run it at once:
the sweep's mark is fenced and the purge picks with ``SKIP LOCKED``, so there is no leader election
and no lock. A failing tick (the database away) is logged by class name and tried again at the next
one. Cancellation is never swallowed.

Lease, retry, sweep and retention times come from each process's own clock: a deployment on several
hosts needs synchronised clocks (the grace setting absorbs small skew, not hours).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import psycopg

from brain.config import Settings
from brain.core import job_retention, run_sweep
from brain.core.job_types import Clock, read_clock

logger = logging.getLogger(__name__)
Connect = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]
Wait = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class MaintenanceResult:
    swept: int
    purged: int


async def run_once(
    connect: Connect,
    settings: Settings,
    clock: Clock,
    *,
    stop_event: asyncio.Event | None = None,
) -> MaintenanceResult:
    """One sweep, then one purge, on one connection from ``connect``."""
    now = read_clock(clock)
    grace = timedelta(seconds=settings.sync_run_stale_grace_seconds)
    async with connect() as conn:
        swept = await run_sweep.sweep(conn, now, grace)
        purged = await job_retention.purge(conn, now, settings, stop_event=stop_event)
    return MaintenanceResult(len(swept), purged)


async def _stoppable_wait(stop_event: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)


async def run(
    connect: Connect,
    settings: Settings,
    stop_event: asyncio.Event,
    *,
    clock: Clock,
    wait: Wait | None = None,
) -> None:
    """Tick until ``stop_event`` is set."""
    pause = wait if wait is not None else (lambda seconds: _stoppable_wait(stop_event, seconds))
    while not stop_event.is_set():
        try:
            await run_once(connect, settings, clock, stop_event=stop_event)
        except Exception as error:
            logger.warning(
                "maintenance tick failed", extra={"fields": {"error_class": type(error).__name__}}
            )
        await pause(settings.maintenance_interval_seconds)
