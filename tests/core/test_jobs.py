"""``brain.core.jobs`` on real PostgreSQL: schema, enqueue, lease, heartbeat, retry, crash recovery.

Every time comes from an injected ``FakeClock``; nothing sleeps (M02-4 criteria 1 to 6 and 10 and
the M02-10 clock amendment). Tests run one after another; ``jobs_url`` empties the table first.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from brain.core import jobs, retry_policy
from brain.core.jobs import InvalidJob, Job, LeaseLost
from tests.core.jobs_support import LEAK, T0, AConn, FakeClock, scalar, snapshot, unique_kind

pytestmark = pytest.mark.anyio
Opener = Callable[[], Awaitable[AConn]]


async def put(conn: AConn, clock: FakeClock, kind: str, key: str | None = None, **kw: Any) -> Job:
    job_id = await jobs.enqueue(conn, kind, {}, key or f"key-{uuid4()}", clock=clock, **kw)
    job = await jobs.get(conn, job_id)
    assert job is not None
    return job


# ---- criterion 1: the table -------------------------------------------------------------------


async def test_columns_and_types(jconn: AConn) -> None:
    cursor = await jconn.execute(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'jobs' ORDER BY ordinal_position"
    )
    columns = {name: (kind, nullable) for name, kind, nullable in await cursor.fetchall()}
    assert columns == {
        "id": ("uuid", "NO"),
        "kind": ("text", "NO"),
        "payload": ("jsonb", "NO"),
        "idempotency_key": ("text", "NO"),
        "state": ("text", "NO"),
        "attempts": ("integer", "NO"),
        "max_attempts": ("integer", "NO"),
        "run_after": ("timestamp with time zone", "NO"),
        "lease_owner": ("text", "YES"),
        "lease_until": ("timestamp with time zone", "YES"),
        "last_error": ("text", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
    }


_INSERT = (
    "INSERT INTO jobs (kind, idempotency_key, state, attempts, max_attempts, run_after, "
    "lease_owner, lease_until, last_error, created_at, updated_at) "
    "VALUES ('k', %s, %s, %s, %s, now(), %s, %s, %s, now(), now())"
)


@pytest.mark.parametrize("state", ["queued", "running", "succeeded", "failed", "dead"])
async def test_the_five_states_are_accepted(jconn: AConn, state: str) -> None:
    owner = ("w", T0) if state == "running" else (None, None)
    await jconn.execute(_INSERT.encode(), (f"k-{state}", state, 0, 5, *owner, None))


@pytest.mark.parametrize(
    ("name", "values"),
    [
        ("jobs_state_check", ("bogus", 0, 5, None, None, None)),
        ("jobs_lease_matches_state", ("running", 1, 5, None, None, None)),
        ("jobs_lease_matches_state", ("running", 1, 5, "w", None, None)),
        ("jobs_lease_matches_state", ("queued", 0, 5, "w", T0, None)),
        ("jobs_lease_matches_state", ("succeeded", 1, 5, "w", T0, None)),
        ("jobs_attempts_check", ("queued", 6, 5, None, None, None)),
        ("jobs_attempts_check", ("queued", -1, 5, None, None, None)),
        ("jobs_max_attempts_check", ("queued", 0, 0, None, None, None)),
        ("jobs_last_error_length", ("dead", 1, 5, None, None, "x" * 2001)),
        ("jobs_lease_owner_not_blank", ("running", 1, 5, " ", T0, None)),
    ],
)
async def test_constraints_refuse_invalid_rows(
    jconn: AConn, name: str, values: tuple[Any, ...]
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation) as raised:
        await jconn.execute(_INSERT.encode(), ("bad", *values))
    assert raised.value.diag.constraint_name == name


async def test_the_idempotency_key_is_unique(jconn: AConn) -> None:
    await jconn.execute(_INSERT.encode(), ("same", "queued", 0, 5, None, None, None))
    with pytest.raises(psycopg.errors.UniqueViolation):
        await jconn.execute(_INSERT.encode(), ("same", "queued", 0, 5, None, None, None))


# ---- criterion 2: enqueue ---------------------------------------------------------------------


async def test_enqueue_twice_with_one_key_returns_the_same_job_and_one_row(jconn: AConn) -> None:
    clock = FakeClock()
    first = await jobs.enqueue(jconn, "sync", {"n": 1}, "sync:a:1", clock=clock)
    clock.advance(60)
    second = await jobs.enqueue(jconn, "other", {"n": 2}, "sync:a:1", clock=clock)
    assert first == second
    assert await scalar(jconn, "SELECT count(*) FROM jobs WHERE idempotency_key = 'sync:a:1'") == 1
    job = await jobs.get(jconn, first)
    assert job is not None
    assert (job.kind, job.payload, job.created_at) == ("sync", {"n": 1}, T0)  # the first wins


async def test_concurrent_enqueues_of_one_key_make_one_job(open_connection: Opener) -> None:
    conns = [await open_connection() for _ in range(8)]
    clock = FakeClock()
    ids = await asyncio.gather(*(jobs.enqueue(c, "k", {}, "one-key", clock=clock) for c in conns))
    assert len(set(ids)) == 1
    assert await scalar(conns[0], "SELECT count(*) FROM jobs") == 1


async def test_enqueue_stores_a_queued_job_due_now_by_default(jconn: AConn) -> None:
    job = await put(jconn, FakeClock(), "sync", "k1", max_attempts=3)
    assert (job.state, job.attempts, job.max_attempts) == ("queued", 0, 3)
    assert (job.run_after, job.created_at, job.updated_at) == (T0, T0, T0)
    assert (job.lease_owner, job.lease_until, job.last_error) == (None, None, None)


async def test_a_job_with_a_later_run_after_is_not_leased_before_it(jconn: AConn) -> None:
    clock = FakeClock()
    kind = unique_kind()
    later = T0 + timedelta(minutes=10)
    await jobs.enqueue(jconn, kind, {}, "later", later, clock=clock)
    assert await jobs.lease(jconn, "w", [kind], 30, clock=clock) is None
    clock.advance(599)
    assert await jobs.lease(jconn, "w", [kind], 30, clock=clock) is None
    clock.advance(1)
    leased = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
    assert leased is not None
    assert leased.run_after == later


async def test_run_after_in_another_zone_is_stored_as_the_same_instant(jconn: AConn) -> None:
    zone = timezone(timedelta(hours=5))
    job_id = await jobs.enqueue(
        jconn, "k", {}, "zoned", datetime(2030, 1, 1, 20, 0, tzinfo=zone), clock=FakeClock()
    )
    job = await jobs.get(jconn, job_id)
    assert job is not None
    assert job.run_after == datetime(2030, 1, 1, 15, 0, tzinfo=UTC)
    assert job.run_after.tzinfo is UTC


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [
        (("", {}, "k"), {}),
        ((" ", {}, "k"), {}),
        (("k", {}, ""), {}),
        (("k", {}, "  "), {}),
        (("k\x00", {}, "k"), {}),
        (("k", {}, "k" * 513), {}),
        (("k", {}, 7), {}),
        ((b"k", {}, "k"), {}),
        (("k", {}, "k"), {"max_attempts": 0}),
        (("k", {}, "k"), {"max_attempts": True}),
        (("k", {}, "k"), {"max_attempts": 1.5}),
        (("k", {"a": float("nan")}, "k"), {}),
        (("k", {"a": {1, 2}}, "k"), {}),
        (("k", {"a": object()}, "k"), {}),
        (("k", [1, 2], "k"), {}),
        (("k", None, "k"), {}),
        (("k", {"a": "x\x00y"}, "k"), {}),
        (("k", {}, "k"), {"run_after": datetime(2030, 1, 1)}),
    ],
)
async def test_enqueue_refuses_invalid_arguments_and_adds_nothing(
    jconn: AConn, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> None:
    with pytest.raises(InvalidJob):
        await jobs.enqueue(jconn, *args, clock=FakeClock(), **kwargs)
    assert await scalar(jconn, "SELECT count(*) FROM jobs") == 0


async def test_an_invalid_payload_error_does_not_echo_the_payload(jconn: AConn) -> None:
    with pytest.raises(InvalidJob) as raised:
        await jobs.enqueue(jconn, "k", {"v": f"{LEAK}\x00"}, "k", clock=FakeClock())
    assert LEAK not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


async def test_job_repr_has_no_payload_or_key(jconn: AConn) -> None:
    job_id = await jobs.enqueue(jconn, "k", {"v": LEAK}, f"key-{LEAK}", clock=FakeClock())
    job = await jobs.get(jconn, job_id)
    assert job is not None
    assert LEAK not in repr(job)


# ---- criterion 3: lease -----------------------------------------------------------------------


async def test_lease_marks_the_job_running_for_its_worker(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    queued = await put(jconn, clock, kind)
    clock.advance(5)
    job = await jobs.lease(jconn, "worker-1", [kind], 30, clock=clock)
    assert job is not None
    assert job.id == queued.id
    assert (job.state, job.attempts, job.lease_owner) == ("running", 1, "worker-1")
    assert job.lease_until == clock.now + timedelta(seconds=30)
    assert job.updated_at == clock.now
    assert await jobs.get(jconn, job.id) == job


async def test_no_second_lease_while_the_lease_holds(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    assert await jobs.lease(jconn, "w1", [kind], 30, clock=clock) is not None
    clock.advance(29)
    assert await jobs.lease(jconn, "w2", [kind], 30, clock=clock) is None


async def test_lease_takes_the_oldest_due_job_first(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    newer = await jobs.enqueue(jconn, kind, {}, "n", T0 - timedelta(minutes=1), clock=clock)
    oldest = await jobs.enqueue(jconn, kind, {}, "o", T0 - timedelta(minutes=9), clock=clock)
    middle = await jobs.enqueue(jconn, kind, {}, "m", T0 - timedelta(minutes=5), clock=clock)
    not_due = await jobs.enqueue(jconn, kind, {}, "x", T0 + timedelta(minutes=1), clock=clock)
    order = []
    for _ in range(4):
        job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
        order.append(None if job is None else job.id)
    assert order == [oldest, middle, newer, None]
    assert not_due not in order


async def test_equal_run_after_goes_by_creation_order(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    ids = []
    for n in range(5):
        ids.append(await jobs.enqueue(jconn, kind, {}, f"k{n}", T0, clock=clock))
        clock.advance(1)
    leased = [(await jobs.lease(jconn, "w", [kind], 30, clock=clock)) for _ in ids]
    assert [j.id for j in leased if j] == ids


async def test_lease_only_takes_the_requested_kinds(jconn: AConn) -> None:
    clock, a, b = FakeClock(), unique_kind("a"), unique_kind("b")
    job_b = await put(jconn, clock, b)
    assert await jobs.lease(jconn, "w", [a], 30, clock=clock) is None
    assert await jobs.lease(jconn, "w", [], 30, clock=clock) is None
    taken = await jobs.lease(jconn, "w", [a, b], 30, clock=clock)
    assert taken is not None
    assert taken.id == job_b.id


async def test_kinds_none_leases_any_kind(jconn: AConn) -> None:
    clock = FakeClock()
    queued = await put(jconn, clock, unique_kind())
    taken = await jobs.lease(jconn, "w", None, 30, clock=clock)
    assert taken is not None
    assert taken.id == queued.id


@pytest.mark.parametrize("kinds", ["sync", b"sync", [1], [""], ["a\x00"]])
async def test_bad_kinds_are_refused(jconn: AConn, kinds: Any) -> None:
    with pytest.raises(InvalidJob):
        await jobs.lease(jconn, "w", kinds, 30, clock=FakeClock())


@pytest.mark.parametrize("seconds", [0, -1, float("nan"), float("inf"), True, "30", None, 86_401])
async def test_bad_lease_lengths_are_refused(jconn: AConn, seconds: Any) -> None:
    clock = FakeClock()
    await put(jconn, clock, "k")
    with pytest.raises(InvalidJob):
        await jobs.lease(jconn, "w", None, seconds, clock=clock)
    assert await scalar(jconn, "SELECT count(*) FROM jobs WHERE state = 'running'") == 0


@pytest.mark.parametrize("worker_id", ["", " ", "w\x00", 7, None])
async def test_bad_worker_ids_are_refused(jconn: AConn, worker_id: Any) -> None:
    with pytest.raises(InvalidJob):
        await jobs.lease(jconn, worker_id, None, 30, clock=FakeClock())


async def test_a_held_row_lock_is_skipped_not_waited_for(open_connection: Opener) -> None:
    """FOR UPDATE SKIP LOCKED: a job locked by another transaction is passed over at once."""
    holder, worker = await open_connection(), await open_connection()
    clock, kind = FakeClock(), unique_kind()
    first = await jobs.enqueue(holder, kind, {}, "a", T0 - timedelta(minutes=2), clock=clock)
    second = await jobs.enqueue(holder, kind, {}, "b", T0 - timedelta(minutes=1), clock=clock)
    async with holder.transaction():
        await holder.execute(b"SELECT id FROM jobs WHERE id = %s FOR UPDATE", (first,))
        taken = await asyncio.wait_for(jobs.lease(worker, "w", [kind], 30, clock=clock), 10)
        assert taken is not None
        assert taken.id == second
        assert await asyncio.wait_for(jobs.lease(worker, "w", [kind], 30, clock=clock), 10) is None
    again = await jobs.lease(worker, "w", [kind], 30, clock=clock)
    assert again is not None
    assert again.id == first


async def test_eight_concurrent_workers_lease_each_of_200_jobs_exactly_once(
    open_connection: Opener,
) -> None:
    clock, kind = FakeClock(), unique_kind()
    setup = await open_connection()
    ids = {await jobs.enqueue(setup, kind, {}, f"j{n}", clock=clock) for n in range(200)}
    assert len(ids) == 200
    conns = [await open_connection() for _ in range(8)]

    async def work(worker: int, conn: AConn) -> list[Job]:
        taken: list[Job] = []
        while (job := await jobs.lease(conn, f"w{worker}", [kind], 60, clock=clock)) is not None:
            taken.append(job)
        return taken

    per_worker = await asyncio.gather(*(work(n, c) for n, c in enumerate(conns)))
    leased = [job for taken in per_worker for job in taken]
    assert len(leased) == 200
    assert {job.id for job in leased} == ids
    assert all(job.attempts == 1 for job in leased)
    assert sum(1 for taken in per_worker if taken) > 1  # the work really was shared
    cursor = await setup.execute(b"SELECT attempts, state FROM jobs WHERE kind = %s", (kind,))
    assert set(await cursor.fetchall()) == {(1, "running")}


async def test_a_lease_inside_a_rolled_back_transaction_leaves_the_job_queued(
    jobs_url: str,
) -> None:
    clock, kind = FakeClock(), unique_kind()
    async with await psycopg.AsyncConnection.connect(jobs_url) as conn:
        job = await put(conn, clock, kind)
        await conn.commit()
        with pytest.raises(RuntimeError):  # noqa: PT012 (the lease must happen inside the block)
            async with conn.transaction():
                assert await jobs.lease(conn, "w", [kind], 30, clock=clock) is not None
                raise RuntimeError("abort")
        assert await jobs.get(conn, job.id) == job


# ---- criterion 4: heartbeat, complete and fail only for the holder ----------------------------


async def test_heartbeat_extends_the_lease_of_its_holder(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    assert job is not None
    clock.advance(20)
    beat = await jobs.heartbeat(jconn, job, 30, clock=clock)
    assert beat.lease_until == clock.now + timedelta(seconds=30)
    assert (beat.state, beat.attempts, beat.lease_owner) == ("running", 1, "w1")
    clock.advance(25)  # past the first expiry (30 s), inside the extended one (50 s)
    assert await jobs.lease(jconn, "w2", [kind], 30, clock=clock) is None


async def test_heartbeat_never_shortens_a_lease(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 600, clock=clock)
    assert job is not None
    beat = await jobs.heartbeat(jconn, job, 10, clock=clock)
    assert beat.lease_until == job.lease_until


@pytest.mark.parametrize("action", ["heartbeat", "complete", "fail"])
async def test_another_worker_cannot_act_on_a_lease(jconn: AConn, action: str) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    assert job is not None
    before = await snapshot(jconn, job.id)
    intruder = Job(**{**job.__dict__, "lease_owner": "w2"})
    with pytest.raises(LeaseLost):
        await call(action, jconn, intruder, clock)
    assert await snapshot(jconn, job.id) == before


@pytest.mark.parametrize("action", ["heartbeat", "complete", "fail"])
async def test_an_expired_lease_cannot_be_used_even_if_nobody_took_the_job(
    jconn: AConn, action: str
) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    assert job is not None
    clock.advance(30)  # lease_until == now: expired, as the lease query also decides
    before = await snapshot(jconn, job.id)
    with pytest.raises(LeaseLost):
        await call(action, jconn, job, clock)
    assert await snapshot(jconn, job.id) == before


@pytest.mark.parametrize("action", ["heartbeat", "complete", "fail"])
async def test_a_worker_whose_job_was_taken_over_is_rejected_and_changes_nothing(
    jconn: AConn, action: str
) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    old = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    clock.advance(31)
    new = await jobs.lease(jconn, "w2", [kind], 30, clock=clock)
    assert old is not None
    assert new is not None
    before = await snapshot(jconn, new.id)
    with pytest.raises(LeaseLost):
        await call(action, jconn, old, clock)
    assert await snapshot(jconn, new.id) == before
    done = await jobs.complete(jconn, new, clock=clock)  # the new holder is unaffected
    assert done.state == "succeeded"


@pytest.mark.parametrize("action", ["heartbeat", "complete", "fail"])
async def test_the_same_worker_id_with_a_stale_job_is_fenced_by_the_attempt(
    jconn: AConn, action: str
) -> None:
    """A restarted worker that reuses its id must not act for the lease it lost (fencing)."""
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    stale = await jobs.lease(jconn, "same", [kind], 30, clock=clock)
    clock.advance(31)
    fresh = await jobs.lease(jconn, "same", [kind], 30, clock=clock)
    assert stale is not None
    assert fresh is not None
    assert (stale.attempts, fresh.attempts) == (1, 2)
    before = await snapshot(jconn, fresh.id)
    with pytest.raises(LeaseLost):
        await call(action, jconn, stale, clock)
    assert await snapshot(jconn, fresh.id) == before


@pytest.mark.parametrize("action", ["heartbeat", "complete", "fail"])
async def test_a_finished_job_and_an_unknown_job_cannot_be_acted_on(
    jconn: AConn, action: str
) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    assert job is not None
    await jobs.complete(jconn, job, clock=clock)
    before = await snapshot(jconn, job.id)
    with pytest.raises(LeaseLost):
        await call(action, jconn, job, clock)
    assert await snapshot(jconn, job.id) == before
    ghost = Job(**{**job.__dict__, "id": uuid4()})
    with pytest.raises(LeaseLost):
        await call(action, jconn, ghost, clock)


async def call(action: str, conn: AConn, job: Job, clock: FakeClock) -> Job:
    if action == "heartbeat":
        return await jobs.heartbeat(conn, job, 30, clock=clock)
    if action == "complete":
        return await jobs.complete(conn, job, clock=clock)
    return await jobs.fail(conn, job, "Boom", clock=clock)


async def test_complete_releases_the_lease(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    assert job is not None
    clock.advance(3)
    done = await jobs.complete(jconn, job, clock=clock)
    assert (done.state, done.lease_owner, done.lease_until) == ("succeeded", None, None)
    assert (done.attempts, done.updated_at) == (1, clock.now)
    clock.advance(1000)
    assert await jobs.lease(jconn, "w2", [kind], 30, clock=clock) is None  # never runs again


# ---- criterion 5: crash recovery --------------------------------------------------------------


async def test_a_job_whose_lease_expired_is_leased_again_by_another_worker(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    queued = await put(jconn, clock, kind)
    first = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)  # leased, never completed
    assert first is not None
    clock.advance(29)
    assert await jobs.lease(jconn, "w2", [kind], 30, clock=clock) is None  # still held
    clock.advance(1)  # now == lease_until
    second = await jobs.lease(jconn, "w2", [kind], 30, clock=clock)
    assert second is not None
    assert second.id == queued.id
    assert (second.lease_owner, second.attempts, second.state) == ("w2", 2, "running")
    assert second.lease_until == clock.now + timedelta(seconds=30)


async def test_a_job_that_keeps_expiring_ends_dead_after_its_last_attempt(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    queued = await put(jconn, clock, kind, max_attempts=2)
    for attempt in (1, 2):
        job = await jobs.lease(jconn, f"w{attempt}", [kind], 30, clock=clock)
        assert job is not None
        assert job.attempts == attempt
        clock.advance(30)
    assert await jobs.lease(jconn, "w3", [kind], 30, clock=clock) is None
    dead = await jobs.get(jconn, queued.id)
    assert dead is not None
    assert (dead.state, dead.attempts, dead.lease_owner, dead.lease_until) == (
        "dead",
        2,
        None,
        None,
    )
    assert dead.last_error == jobs.EXHAUSTED_TEXT
    clock.advance(10_000)
    assert await jobs.lease(jconn, "w4", None, 30, clock=clock) is None


# ---- criterion 6: fail, retry and dead --------------------------------------------------------


async def test_fail_schedules_a_retry_with_the_policy_delay(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    queued = await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w1", [kind], 30, clock=clock)
    assert job is not None
    clock.advance(2)
    failed = await jobs.fail(jconn, job, "ConnectorError", clock=clock)
    due = retry_policy.next_run_after(1, clock.now, queued.id)
    assert (failed.state, failed.attempts, failed.last_error) == ("failed", 1, "ConnectorError")
    assert (failed.run_after, failed.lease_owner, failed.lease_until) == (due, None, None)
    assert failed.updated_at == clock.now
    assert await jobs.lease(jconn, "w2", [kind], 30, clock=clock) is None
    clock.now = due - timedelta(microseconds=1)
    assert await jobs.lease(jconn, "w2", [kind], 30, clock=clock) is None
    clock.now = due
    again = await jobs.lease(jconn, "w2", [kind], 30, clock=clock)
    assert again is not None
    assert (again.id, again.attempts, again.last_error) == (queued.id, 2, "ConnectorError")


async def test_each_retry_waits_longer_until_the_last_attempt_makes_the_job_dead(
    jconn: AConn,
) -> None:
    clock, kind = FakeClock(), unique_kind()
    queued = await put(jconn, clock, kind, max_attempts=4)
    delays, states = [], []
    for attempt in range(1, 5):
        job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
        assert job is not None
        assert job.attempts == attempt
        failed = await jobs.fail(jconn, job, f"Err{attempt}", clock=clock)
        states.append(failed.state)
        delays.append((failed.run_after - clock.now).total_seconds())
        clock.now = failed.run_after
    assert states == ["failed", "failed", "failed", "dead"]
    for attempt, delay in enumerate(delays[:3], 1):
        assert delay == pytest.approx(retry_policy.delay_seconds(attempt, queued.id))
    assert delays[0] < delays[1] < delays[2]
    dead = await jobs.get(jconn, queued.id)
    assert dead is not None
    assert (dead.state, dead.attempts, dead.last_error) == ("dead", 4, "Err4")
    assert (dead.lease_owner, dead.lease_until) == (None, None)
    clock.advance(1_000_000)
    assert await jobs.lease(jconn, "w", [kind], 30, clock=clock) is None  # dead stays dead


async def test_a_job_with_one_attempt_is_dead_after_its_first_failure(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind, max_attempts=1)
    job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
    assert job is not None
    assert (await jobs.fail(jconn, job, "Boom", clock=clock)).state == "dead"


async def test_last_error_is_cut_to_2000_characters(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
    assert job is not None
    failed = await jobs.fail(jconn, job, "é" * 5000, clock=clock)
    assert failed.last_error == "é" * 2000
    stored = await scalar(jconn, "SELECT char_length(last_error) FROM jobs WHERE id = %s", job.id)
    assert stored == 2000


async def test_last_error_may_hold_exactly_2000_characters(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
    assert job is not None
    assert (await jobs.fail(jconn, job, "x" * 2000, clock=clock)).last_error == "x" * 2000


@pytest.mark.parametrize("error", ["a\x00b", "a\ud800b", "\x00"])
async def test_an_error_text_the_database_would_refuse_is_cleaned_not_raised(
    jconn: AConn, error: str
) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
    assert job is not None
    failed = await jobs.fail(jconn, job, error, clock=clock)
    assert failed.state == "failed"
    assert failed.last_error is not None
    assert "\x00" not in failed.last_error


@pytest.mark.parametrize("error", [None, 7, b"x", ValueError("x")])
async def test_fail_takes_text_only_never_an_exception(jconn: AConn, error: Any) -> None:
    clock, kind = FakeClock(), unique_kind()
    await put(jconn, clock, kind)
    job = await jobs.lease(jconn, "w", [kind], 30, clock=clock)
    assert job is not None
    with pytest.raises(InvalidJob):
        await jobs.fail(jconn, job, error, clock=clock)
    assert (await jobs.get(jconn, job.id)) == job


# ---- M02-10 amendment 2: the clock and UTC ----------------------------------------------------


async def test_times_stored_and_returned_are_utc_and_equal_to_the_clock(jconn: AConn) -> None:
    clock, kind = FakeClock(), unique_kind()
    await jconn.execute("SET TIME ZONE 'America/New_York'")  # the session zone must not leak in
    job_id = await jobs.enqueue(jconn, kind, {}, "k", clock=clock)
    clock.advance(7)
    leased = await jobs.lease(jconn, "w", [kind], 45, clock=clock)
    assert leased is not None
    assert leased.id == job_id
    assert leased.lease_until == clock.now + timedelta(seconds=45)
    assert leased.run_after == T0
    got = await jobs.get(jconn, job_id)
    assert got == leased
    for job in (leased, got):
        assert job is not None
        for value in (job.run_after, job.lease_until, job.created_at, job.updated_at):
            assert value is not None
            assert type(value) is datetime
            assert value.tzinfo is UTC
    raw = await scalar(jconn, "SELECT lease_until FROM jobs WHERE id = %s", job_id)
    assert raw == leased.lease_until


async def test_the_default_clock_is_exactly_utc() -> None:
    now = jobs.utc_now()
    assert type(now) is datetime
    assert now.tzinfo is UTC
    assert abs(now - datetime.now(UTC)) < timedelta(seconds=5)


class _Stamp(datetime):
    pass


_BAD_CLOCKS = [
    lambda: datetime(2030, 1, 1, 12, 0),  # naive
    lambda: datetime(2030, 1, 1, 14, 0, tzinfo=timezone(timedelta(hours=2))),  # not UTC
    lambda: _Stamp(2030, 1, 1, 12, 0, tzinfo=UTC),  # a subclass
    lambda: "2030-01-01T12:00:00+00:00",
    lambda: None,
]


@pytest.mark.parametrize("bad", _BAD_CLOCKS)
async def test_a_clock_that_is_not_exactly_utc_is_refused_everywhere(
    jconn: AConn, bad: Callable[[], Any]
) -> None:
    kind = unique_kind()
    good = FakeClock()
    job = await put(jconn, good, kind)
    leased = await jobs.lease(jconn, "w", [kind], 30, clock=good)
    assert leased is not None
    before = await snapshot(jconn, job.id)
    with pytest.raises(InvalidJob):
        await jobs.enqueue(jconn, kind, {}, "other", clock=bad)
    with pytest.raises(InvalidJob):
        await jobs.lease(jconn, "w", [kind], 30, clock=bad)
    with pytest.raises(InvalidJob):
        await jobs.heartbeat(jconn, leased, 30, clock=bad)
    with pytest.raises(InvalidJob):
        await jobs.complete(jconn, leased, clock=bad)
    with pytest.raises(InvalidJob):
        await jobs.fail(jconn, leased, "Boom", clock=bad)
    assert await snapshot(jconn, job.id) == before
    assert await scalar(jconn, "SELECT count(*) FROM jobs") == 1
