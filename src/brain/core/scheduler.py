"""The scheduler: enqueue a ``sync`` job per due source schedule and a ``reconcile`` job per due
reconcile schedule (spec D3, M02-5 criterion 3 as changed by ``docs/work/M12-20.md`` decision 7).

``tick(conn, now, freshness)`` is a function of the clock it is given (UTC, injected: no test
sleeps). For each enabled source and each schedule it takes the latest due time not after ``now``
(never a backlog, so the queue holds about one job per enabled source and schedule) and enqueues
a job with the idempotency key ``sync:<source_id>:<due time>`` or
``reconcile:<source_id>:<due time>``. The queue's key makes a second tick, or a tick in another
process, a no-op: ``jobs.enqueue`` re-reads the key after a conflict, which is correct at READ
COMMITTED, so ``tick`` never runs inside a REPEATABLE READ or SERIALIZABLE transaction. A source
with a schedule that does not parse is logged (its id and the schedule kind only) and left out;
the others are scheduled.

The tick reads no source settings (``sources.list_scheduled``; ``docs/work/M12-27.md``): a source
whose row cannot be read is still scheduled, and its own jobs fail. Any other error while one
source is handled is logged (its id, the schedule kind and the class name only) and the tick goes
on; a database error ends the tick, because the connection may be unusable.

A due time is **held**, and adds no job, while a job of the same kind and source is due in the
queue, runs, or waits after a rate limit (``brain.core.scheduled_holds``): that job does the same
work, and jobs that piled up would all start when the limit ends. ``tick`` then returns the job that
holds the due time. The tick after that job ended adds the latest due time. A job that failed for
any other reason holds nothing, and a sync never holds a reconcile.

D5 and amendment M02-9 1: a reconcile schedule whose longest gap, over the next year, exceeds the
permission freshness window of the source's connector type cannot keep its evidence fresh. The
scheduler **warns** (one log record per source and tick: the source id, the connector type and
both durations) and still schedules the source; a source with no reconcile schedule gets the same
warning. At start-up it logs one warning per ``BRAIN_PERMISSION_FRESHNESS__<type>`` key whose type
is not registered (the type only), since such an override can never apply.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core import jobs, scheduled_holds
from brain.core.catalog import sources
from brain.core.catalog.sources import Scheduled
from brain.core.cron_calc import InvalidCron, longest_gap, previous_at_or_before
from brain.core.job_types import Clock, read_clock
from brain.permissions.permission_policy import Freshness

SYNC = "sync"
RECONCILE = "reconcile"
logger = logging.getLogger(__name__)
Connect = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]
Wait = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class ScheduledJob:
    kind: str
    source_id: UUID
    due: datetime
    job_id: UUID


def job_key(kind: str, source_id: UUID, due: datetime) -> str:
    """``sync:<source_id>:<due time>`` or ``reconcile:<source_id>:<due time>`` (UTC)."""
    return f"{kind}:{source_id}:{due.strftime('%Y-%m-%dT%H:%M:%SZ')}"


def _fields(**values: object) -> dict[str, dict[str, object]]:
    return {"fields": dict(values)}


def _warn_freshness(source: Scheduled, now: datetime, freshness: Freshness) -> None:
    window = freshness.window(source.connector_type)
    gap = None
    if source.reconcile_schedule is not None:
        try:
            gap = longest_gap(source.reconcile_schedule, now)
        except InvalidCron:
            gap = None
    if gap is not None and gap <= window:
        return
    logger.warning(
        "reconcile schedule cannot meet the permission freshness window",
        extra=_fields(
            source_id=str(source.id),
            connector_type=source.connector_type,
            reconcile_gap_seconds=None if gap is None else int(gap.total_seconds()),
            freshness_seconds=int(window.total_seconds()),
        ),
    )


@contextmanager
def _contained(source_id: UUID, kind: str) -> Iterator[None]:
    """One source's failure does not end the tick. A database error does, and cancellation
    (not an ``Exception``) is never caught."""
    try:
        yield
    except psycopg.Error:
        raise
    except Exception as exc:
        logger.warning(
            "scheduling a source failed",
            extra=_fields(
                source_id=str(source_id), schedule_kind=kind, error_class=type(exc).__name__
            ),
        )


async def _due(
    conn: psycopg.AsyncConnection[Any],
    source: Scheduled,
    kind: str,
    schedule: str | None,
    now: datetime,
    held: Mapping[tuple[str, str], UUID],
) -> ScheduledJob | None:
    if schedule is None:
        return None
    try:
        due = previous_at_or_before(schedule, now)
    except InvalidCron:
        logger.warning(
            "invalid schedule", extra=_fields(source_id=str(source.id), schedule_kind=kind)
        )
        return None
    holder = held.get((kind, str(source.id)))
    if holder is not None:
        return ScheduledJob(kind, source.id, due, holder)
    job_id = await jobs.enqueue(
        conn,
        kind,
        {"source_id": str(source.id)},
        job_key(kind, source.id, due),
        due,
        clock=lambda: now,
    )
    return ScheduledJob(kind, source.id, due, job_id)


async def tick(
    conn: psycopg.AsyncConnection[Any], now: datetime, freshness: Freshness
) -> list[ScheduledJob]:
    """Enqueue what is due at ``now``; returns, for each due time, the job for it: new,
    already there, or the one that holds the due time."""
    now = read_clock(lambda: now)
    async with conn.transaction():  # the reads; each enqueue below is its own transaction
        enabled = await sources.list_scheduled(conn)
        held = await scheduled_holds.holders(conn, (SYNC, RECONCILE), now)
    scheduled: list[ScheduledJob] = []
    for source in enabled:
        with _contained(source.id, RECONCILE):  # the warning is about the reconcile schedule
            _warn_freshness(source, now, freshness)
        for kind, schedule in ((SYNC, source.schedule), (RECONCILE, source.reconcile_schedule)):
            with _contained(source.id, kind):
                found = await _due(conn, source, kind, schedule, now, held)
                if found is not None:
                    scheduled.append(found)
    return scheduled


def warn_unregistered_overrides(overrides: Collection[str], registered: Collection[str]) -> None:
    """One warning per freshness override whose connector type is not registered (type only)."""
    for connector_type in sorted(set(overrides) - set(registered)):
        logger.warning(
            "permission freshness override for a connector type that is not registered",
            extra=_fields(connector_type=connector_type),
        )


async def _stoppable_wait(stop_event: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)


async def run(
    connect: Connect,
    freshness: Freshness,
    stop_event: asyncio.Event,
    *,
    tick_seconds: float,
    overrides: Collection[str] = (),
    registered: Collection[str] = (),
    clock: Clock,
    wait: Wait | None = None,
) -> None:
    """Tick until ``stop_event`` is set. A failing tick (the database away) is logged by class
    name and tried again at the next one; cancellation is never swallowed."""
    warn_unregistered_overrides(overrides, registered)
    pause = wait if wait is not None else (lambda seconds: _stoppable_wait(stop_event, seconds))
    while not stop_event.is_set():
        try:
            async with connect() as conn:
                await tick(conn, read_clock(clock), freshness)
        except Exception as exc:
            logger.warning("scheduler tick failed", extra=_fields(error_class=type(exc).__name__))
        await pause(tick_seconds)
