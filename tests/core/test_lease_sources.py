"""``jobs.lease(..., per_source=True)``: one source, one job, and the hour after which a reconcile
is not passed over any more (M12-51 decision 3, criteria 3 and 4). Real PostgreSQL, the clock is
the test's. Synthetic data only."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from brain.core import engine, jobs, lease_sources
from tests.core.jobs_support import FakeClock

pytestmark = pytest.mark.anyio

A, B = str(uuid4()), str(uuid4())
DAY = 86_400


async def add(
    conn: Any,
    clock: FakeClock,
    kind: str,
    source: str | None = A,
    *,
    state: str = "queued",
    ago: timedelta = timedelta(0),
    lease: timedelta | None = None,
    attempts: int | None = None,
) -> str:
    """One job of ``kind``, due ``ago`` before now; ``lease`` is when a running job's lease ends,
    from now."""
    key = f"{kind}:{uuid4()}"
    job_id = await jobs.enqueue(
        conn,
        kind,
        {} if source is None else {"source_id": source},
        key,
        clock.now - ago,
        clock=clock,
    )
    if state != "queued":
        await conn.execute(
            "UPDATE jobs SET state = %s, attempts = %s, lease_owner = %s, lease_until = %s "
            "WHERE id = %s",
            (
                state,
                1 if attempts is None else attempts,
                "other" if state == "running" else None,
                clock.now + (timedelta(minutes=1) if lease is None else lease)
                if state == "running"
                else None,
                job_id,
            ),
        )
    return key


async def done(conn: Any, key: str) -> None:
    await conn.execute(
        "UPDATE jobs SET state = 'succeeded', lease_owner = NULL, lease_until = NULL "
        "WHERE idempotency_key = %s",
        (key,),
    )


async def take(conn: Any, clock: FakeClock, kinds: list[str] | None = None) -> str | None:
    job = await jobs.lease(conn, "w", kinds, DAY, clock=clock, per_source=True)
    return None if job is None else job.idempotency_key


def test_the_kinds_are_the_engines() -> None:
    assert (lease_sources.SYNC, lease_sources.RECONCILE) == (engine.SYNC, engine.RECONCILE)
    assert timedelta(hours=1) == lease_sources.RECONCILE_WAIT


@pytest.mark.parametrize(
    ("running", "waiting"),
    [("reconcile", "sync"), ("sync", "reconcile"), ("sync", "sync"), ("reconcile", "reconcile")],
)
async def test_one_source_has_one_running_sync_or_reconcile(
    jconn: Any, running: str, waiting: str
) -> None:
    """Mutations: the rule without the reconcile; without the sync."""
    clock = FakeClock()
    await add(jconn, clock, running, state="running")
    held = await add(jconn, clock, waiting, ago=timedelta(seconds=30))
    extraction = await add(jconn, clock, "extract", ago=timedelta(seconds=20))
    other = await add(jconn, clock, waiting, B, ago=timedelta(seconds=10))
    assert await take(jconn, clock) == extraction
    assert await take(jconn, clock) == other
    assert await take(jconn, clock) is None
    await jconn.execute(
        "UPDATE jobs SET state = 'succeeded', lease_owner = NULL, lease_until = NULL "
        "WHERE lease_owner = 'other'"
    )
    assert await take(jconn, clock) == held


async def test_without_the_option_a_lease_is_what_it_was(jconn: Any) -> None:
    clock = FakeClock()
    await add(jconn, clock, "reconcile", state="running")
    waiting = await add(jconn, clock, "sync")
    job = await jobs.lease(jconn, "w", None, 60, clock=clock)
    assert job is not None
    assert job.idempotency_key == waiting


async def test_a_job_without_a_source_is_never_held(jconn: Any) -> None:
    clock = FakeClock()
    await add(jconn, clock, "sync", None, state="running")
    await add(jconn, clock, "reconcile", None, ago=timedelta(hours=3))
    waiting = await add(jconn, clock, "sync", None, ago=timedelta(hours=4))
    assert await take(jconn, clock) == waiting


async def test_a_running_job_whose_lease_has_ended_holds_nothing(jconn: Any) -> None:
    """Mutation: an ended lease that holds."""
    clock = FakeClock()
    await add(jconn, clock, "sync", state="running", lease=timedelta(0))
    waiting = await add(jconn, clock, "sync", ago=timedelta(seconds=1))  # due before it
    assert await take(jconn, clock, ["sync"]) == waiting


@pytest.mark.parametrize("state", ["queued", "failed", "running"])
async def test_from_the_hour_on_no_sync_of_the_source_is_leased(jconn: Any, state: str) -> None:
    """A reconcile that waits, one that waits for its retry, and one whose worker is gone.
    Mutations: no hour; the hour for a queued reconcile only."""
    clock = FakeClock()
    ended = timedelta(0) if state == "running" else None
    reconcile = await add(jconn, clock, "reconcile", state=state, lease=ended)
    old = await add(jconn, clock, "sync", ago=timedelta(hours=2))
    other = await add(jconn, clock, "sync", B)
    clock.advance(3599)
    assert await take(jconn, clock, ["sync"]) == old
    await done(jconn, old)
    held = await add(jconn, clock, "sync", ago=timedelta(hours=2))
    clock.advance(1)
    assert await take(jconn, clock, ["sync"]) == other
    assert await take(jconn, clock, ["sync"]) is None  # the runner for syncs
    assert await take(jconn, clock) == reconcile  # a general runner, before the older sync
    assert await take(jconn, clock) is None  # the reconcile runs now
    await done(jconn, reconcile)
    assert await take(jconn, clock) == held


async def test_a_reconcile_that_is_not_yet_due_holds_nothing(jconn: Any) -> None:
    clock = FakeClock()
    await add(jconn, clock, "reconcile", state="failed", ago=timedelta(hours=-2))
    waiting = await add(jconn, clock, "sync")
    assert await take(jconn, clock) == waiting


async def test_a_reconcile_that_crashed_on_its_last_attempt_holds_no_sync(jconn: Any) -> None:
    """It has no attempt left and only waits to be set ``dead``; the runner for syncs does not
    bury it."""
    clock = FakeClock()
    await add(
        jconn,
        clock,
        "reconcile",
        state="running",
        lease=timedelta(0),
        attempts=5,
        ago=timedelta(hours=3),
    )
    waiting = await add(jconn, clock, "sync")
    assert await take(jconn, clock, ["sync"]) == waiting
