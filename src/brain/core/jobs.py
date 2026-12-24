"""The durable job queue on PostgreSQL (ADR 0001, spec D8): enqueue, lease, retry, complete.

Jobs are rows in ``jobs`` (migration ``0005_jobs``). There is no broker. A worker takes a job with
``lease``: one transaction that picks the oldest due job with ``FOR UPDATE SKIP LOCKED``, so
concurrent workers never wait for each other and never get the same job, marks it ``running`` and
records who holds it (``lease_owner``), until when (``lease_until``) and which attempt it is
(``attempts``, the fencing token). A lease that is not renewed expires, and the job is then leasable
again: that is crash recovery, and the only one, so a handler must be idempotent (D8).

``heartbeat``, ``complete`` and ``fail`` act only for the current holder: the job must be
``running``, owned by the same ``lease_owner`` with the same attempt number, and the lease must not
have expired. Anything else raises :class:`LeaseLost` and changes nothing. A worker whose lease
expired therefore cannot finish a job another worker took over.

All times come from an injected clock (default :func:`utc_now`), never from ``now()`` in SQL. A
clock returns exactly a ``datetime`` with ``tzinfo`` ``datetime.timezone.utc``; anything else is
refused (:class:`InvalidJob`), so no naive or foreign-zone time reaches the database. Times that
come back from the database are normalised with ``brain.core.utc_times.to_utc``.

``fail`` takes the error text it stores and only truncates it (2000 characters); deciding what may
be recorded is the caller's duty. The worker passes the exception's class name, never its text.
Error messages of this module are fixed text: they carry no payload, key or error text.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import psycopg.errors

from brain.core import lease_sources
from brain.core.job_types import (
    DEFAULT_MAX_ATTEMPTS,
    Clock,
    InvalidJob,
    Job,
    JobError,
    LeaseLost,
    check_kinds,
    check_lease_seconds,
    check_text,
    clean_error,
    job_from_row,
    read_clock,
    utc_now,
)
from brain.core.retry_policy import next_run_after
from brain.core.utc_times import to_utc

__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "ENQUEUE_ATTEMPTS",
    "Clock",
    "InvalidJob",
    "Job",
    "JobError",
    "LeaseLost",
    "complete",
    "enqueue",
    "fail",
    "get",
    "heartbeat",
    "lease",
    "utc_now",
]

EXHAUSTED_TEXT = "lease expired on the last attempt"
# Inserts (each with a re-read after a conflict) that ``enqueue`` tries before it gives up.
ENQUEUE_ATTEMPTS = 3

_COLUMNS = (
    "id, kind, payload, idempotency_key, state, attempts, max_attempts, run_after, "
    "lease_owner, lease_until, last_error, created_at, updated_at"
)
_RETURNING = "RETURNING " + _COLUMNS
# The holder of the lease: same owner, same attempt (fencing token), lease not expired.
_HOLDER = (
    "id = %(id)s AND state = 'running' AND lease_owner = %(owner)s AND attempts = %(attempts)s "
    "AND lease_until > %(now)s"
)
_DUE = (
    "attempts < max_attempts AND (%(kinds)s::text[] IS NULL OR kind = ANY(%(kinds)s::text[])) AND "
    "((state IN ('queued', 'failed') AND run_after <= %(now)s) "
    "OR (state = 'running' AND lease_until <= %(now)s))"
)
_BURY = (
    "WITH doomed AS MATERIALIZED (SELECT id FROM jobs WHERE state = 'running' "
    "AND lease_until <= %(now)s AND attempts >= max_attempts "
    "AND (%(kinds)s::text[] IS NULL OR kind = ANY(%(kinds)s::text[])) "
    "ORDER BY id FOR UPDATE SKIP LOCKED) "
    "UPDATE jobs SET state = 'dead', lease_owner = NULL, lease_until = NULL, "
    "last_error = %(error)s, updated_at = %(now)s FROM doomed WHERE jobs.id = doomed.id"
)


def _pick(condition: str) -> str:
    return (
        "WITH picked AS MATERIALIZED (SELECT id FROM jobs WHERE " + condition + " "
        "ORDER BY run_after, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED) "
        "UPDATE jobs SET state = 'running', lease_owner = %(owner)s, lease_until = %(until)s, "
        "attempts = jobs.attempts + 1, updated_at = %(now)s FROM picked WHERE jobs.id = picked.id "
        "RETURNING " + ", ".join("jobs." + c for c in _COLUMNS.split(", "))
    )


_LEASE = _pick(_DUE)
_LEASE_PER_SOURCE = _pick("(" + _DUE + ") AND " + lease_sources.NOT_HELD)


async def enqueue(
    conn: psycopg.AsyncConnection[Any],
    kind: str,
    payload: Mapping[str, Any],
    idempotency_key: str,
    run_after: datetime | None = None,
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    clock: Clock = utc_now,
) -> UUID:
    """Add a job and return its id; an existing ``idempotency_key`` returns that job and adds none.

    The existing job is left as it is, whatever ``kind``, ``payload`` or ``run_after`` this call
    carries: the key names the work, and the first enqueue wins (D8). ``run_after`` defaults to now.

    The insert and the re-read after a conflict are two statements, so this relies on READ COMMITTED
    (each takes a new snapshot): if retention deletes the job between them, the key is free and the
    insert is tried again, at most ``ENQUEUE_ATTEMPTS`` times in all, then :class:`JobError`.
    """
    check_text("kind", kind)
    check_text("idempotency_key", idempotency_key)
    if type(max_attempts) is not int or max_attempts < 1:
        raise InvalidJob("max_attempts must be an integer of at least 1")
    now = read_clock(clock)
    due = now if run_after is None else to_utc(run_after)
    if due is None:
        raise InvalidJob("run_after must be a datetime with a time zone")
    try:
        document = json.dumps(dict(payload), allow_nan=False)
    except (TypeError, ValueError):
        raise InvalidJob("payload must be a JSON object") from None
    params = (kind, document, idempotency_key, max_attempts, due, now, now)
    try:
        async with conn.transaction():
            for _ in range(ENQUEUE_ATTEMPTS):
                cursor = await conn.execute(
                    "INSERT INTO jobs (kind, payload, idempotency_key, max_attempts, run_after, "
                    "created_at, updated_at) VALUES (%s, %s::jsonb, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (idempotency_key) DO NOTHING RETURNING id",
                    params,
                )
                row = await cursor.fetchone()
                if row is not None:
                    break
                # The key exists: ON CONFLICT waits for an uncommitted writer or deleter, but a
                # committed row, locked or not, conflicts at once. A purge can delete it before
                # this re-read; then the next attempt inserts.
                cursor = await conn.execute(
                    "SELECT id FROM jobs WHERE idempotency_key = %s", (idempotency_key,)
                )
                row = await cursor.fetchone()
                if row is not None:
                    break
    except psycopg.errors.DataError:  # for example a NUL escape, which jsonb refuses
        raise InvalidJob("payload must be a JSON object") from None
    if row is None:
        raise JobError("job not found after a key conflict")
    return UUID(str(row[0]))


async def lease(
    conn: psycopg.AsyncConnection[Any],
    worker_id: str,
    kinds: Collection[str] | None,
    lease_seconds: float,
    *,
    clock: Clock = utc_now,
    per_source: bool = False,
) -> Job | None:
    """Take the oldest due job of one of ``kinds`` (None: any kind), or return None.

    Due means ``queued`` or ``failed`` with ``run_after`` reached, or ``running`` with an expired
    lease. The job becomes ``running`` for ``worker_id`` until ``now + lease_seconds`` and its
    ``attempts`` goes up by one. A job whose lease expired on its last attempt is set ``dead``
    instead of being leased again, so a job that kills its worker cannot loop for ever.

    With ``per_source`` the job is the oldest due one that the rules of
    ``brain.core.lease_sources`` do not hold back: one source, one job.
    """
    owner = check_text("worker_id", worker_id)
    wanted = check_kinds(kinds)
    length = check_lease_seconds(lease_seconds)
    if wanted is not None and not wanted:
        return None
    now = read_clock(clock)
    params = {"owner": owner, "kinds": wanted, "now": now, "until": now + length}
    params["overdue"] = now - lease_sources.RECONCILE_WAIT
    query = _LEASE_PER_SOURCE if per_source else _LEASE
    async with conn.transaction():
        await conn.execute(_BURY.encode(), {**params, "error": EXHAUSTED_TEXT})
        cursor = await conn.execute(query.encode(), params)
        row = await cursor.fetchone()
    return None if row is None else job_from_row(row)


async def _as_holder(
    conn: psycopg.AsyncConnection[Any], job: Job, sets: str, now: datetime, **extra: Any
) -> Job:
    params = {"id": job.id, "owner": job.lease_owner, "attempts": job.attempts, "now": now}
    cursor = await conn.execute(
        f"UPDATE jobs SET {sets} WHERE {_HOLDER} {_RETURNING}".encode(), {**params, **extra}
    )
    row = await cursor.fetchone()
    if row is None:
        raise LeaseLost("the lease is not held by this worker")
    return job_from_row(row)


async def heartbeat(
    conn: psycopg.AsyncConnection[Any], job: Job, lease_seconds: float, *, clock: Clock = utc_now
) -> Job:
    """Extend the lease to ``now + lease_seconds`` (never shorter); LeaseLost if not the holder."""
    length = check_lease_seconds(lease_seconds)
    now = read_clock(clock)
    return await _as_holder(
        conn,
        job,
        "lease_until = greatest(lease_until, %(until)s), updated_at = %(now)s",
        now,
        until=now + length,
    )


async def complete(conn: psycopg.AsyncConnection[Any], job: Job, *, clock: Clock = utc_now) -> Job:
    """Mark the job ``succeeded`` and release the lease; LeaseLost if not the holder."""
    now = read_clock(clock)
    return await _as_holder(
        conn,
        job,
        "state = 'succeeded', lease_owner = NULL, lease_until = NULL, updated_at = %(now)s",
        now,
    )


async def fail(
    conn: psycopg.AsyncConnection[Any],
    job: Job,
    error: str,
    *,
    retry_after: int | None = None,
    clock: Clock = utc_now,
) -> Job:
    """Record a failed attempt and release the lease; LeaseLost if not the holder.

    With attempts left the job becomes ``failed`` and runs again at
    ``retry_policy.next_run_after(attempts, now, job.id, retry_after)``; with none left it becomes
    ``dead``. ``retry_after`` is the wait in seconds a rate-limited source asked for, if any.
    ``error`` is stored cut to 2000 characters. It must already be safe to store (a class name and
    fixed text): this function cannot tell a payload value from a message.
    """
    text = clean_error(error)
    now = read_clock(clock)
    if job.attempts >= job.max_attempts:
        return await _as_holder(
            conn,
            job,
            "state = 'dead', lease_owner = NULL, lease_until = NULL, "
            "last_error = %(error)s, updated_at = %(now)s",
            now,
            error=text,
        )
    return await _as_holder(
        conn,
        job,
        "state = 'failed', lease_owner = NULL, lease_until = NULL, last_error = %(error)s, "
        "run_after = %(retry)s, updated_at = %(now)s",
        now,
        error=text,
        retry=next_run_after(job.attempts, now, job.id, retry_after),
    )


async def get(conn: psycopg.AsyncConnection[Any], job_id: UUID) -> Job | None:
    """The job with this id, or None (for diagnostics and tests)."""
    cursor = await conn.execute(f"SELECT {_COLUMNS} FROM jobs WHERE id = %s".encode(), (job_id,))
    row = await cursor.fetchone()
    return None if row is None else job_from_row(row)
