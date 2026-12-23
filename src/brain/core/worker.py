"""The job worker: lease jobs, dispatch them by kind to handlers, complete or fail them.

``run(connect, handlers, stop_event)`` starts ``concurrency`` runners (default 1: one handler at a
time). Each runner loops: ``jobs.lease`` (any kind, or only ``kinds``), run the job's handler,
``complete`` it, or ``fail`` it with a safe error text. A job whose kind has no handler fails with
``no handler`` (it is retried like any other failure, so a worker that has the handler can still
take it); the worker keeps running. The runners hold a database connection only for each queue call,
never while a handler runs, except that the heartbeat takes one for a single statement every
``heartbeat_seconds`` (it waits only for a connection, never for a lock, as long as the handler
does not touch its own ``jobs`` row), so whoever sets ``concurrency`` (M02-5) bounds it by the pool.
It must be an ``int`` of at least 1, else ``ValueError``.

While a handler runs, a heartbeat task extends the lease every ``heartbeat_seconds`` (through the
injected ``sleep``). If the heartbeat finds the lease lost (it expired or another worker took the
job), the handler is cancelled and the job is neither completed nor failed: it is not this
worker's any more. A handler must still be idempotent (D8): a job whose worker crashed, or whose
lease expired while the database was unreachable (two missed beats while a handler holds the pool),
runs again.

What is recorded and logged about a failure is the exception's class name, never its text, ``repr``,
traceback, ``__cause__`` or ``__context__`` (a connector's ``ConnectorError`` text or an adapter
error may carry a value), and only when it passes the rule the guards use
(``engine_reasons.is_class_name``), else ``Exception``. Log calls pass no ``exc_info``.

A failure that is exactly the core's ``RateLimited`` (``docs/work/M12-20.md`` decision 6) hands its
``retry_after`` to ``jobs.fail``, so the retry does not come before the source's limit ends. The
attempt counts like any other. No other error is timed by an attribute it may carry.

What a handler's ``BaseException`` does is decided by ``guard_exceptions.propagates`` in the runner
task, with one worker rule: a bare ``CancelledError`` the handler task raised while the runner is
not cancelling is the handler's own failure, recorded as ``CancelledError``. An ``Exception``, an
``ExceptionGroup``, ``GeneratorExit`` and any other non-exit ``BaseException`` fail the job and the
runner goes on. A ``BaseExceptionGroup`` holding a ``KeyboardInterrupt`` or ``SystemExit`` records
nothing (the job stays ``running`` until its lease expires), the other runners are cancelled and
awaited as on cancellation, and ``run`` raises that same object. A bare ``KeyboardInterrupt`` or
``SystemExit`` leaves the event loop (asyncio re-raises it) and records nothing. Any
``BaseException`` while the runner itself is being cancelled records nothing and the cancellation
propagates.

``on_complete(conn, job)``, if given, runs inside the transaction of ``jobs.complete`` (the pipeline
followers are enqueued there, ``brain.core.engine_pipeline``): if ``complete`` raises ``LeaseLost``
it is not called; if it raises, the transaction rolls back and the job is failed with the error's
class name in a new transaction.

The transaction that completes or fails a job also adds the attempt's time to its source's totals
(``brain.core.job_costs``).

Stopping: when ``stop_event`` is set no new job is leased; jobs already running finish and are
completed or failed first, then ``run`` returns. Cancelling ``run`` is different: ``CancelledError``
is never swallowed. The handlers and heartbeats are cancelled and awaited, then it is re-raised. The
worker does not call ``fail`` for a cancelled job (the database may be gone at shutdown, and the
attempt is already counted): the job stays ``running`` and is leased again when its lease expires.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import psycopg

from brain.core import guard_exceptions, job_costs, jobs
from brain.core.connector_errors import RateLimited
from brain.core.engine_counts import class_name
from brain.core.job_types import Clock, InvalidJob, Job, LeaseLost, check_lease_seconds, utc_now

Handler = Callable[[Job], Awaitable[None]]
Connect = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]
Sleep = Callable[[float], Awaitable[None]]
OnComplete = Callable[[psycopg.AsyncConnection[Any], Job], Awaitable[None]]

NO_HANDLER = "no handler"
DEFAULT_LEASE_SECONDS = 60.0
DEFAULT_POLL_SECONDS = 1.0

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Config:
    connect: Connect
    handlers: Mapping[str, Handler]
    kinds: Collection[str] | None
    lease_seconds: float
    heartbeat_seconds: float
    poll_seconds: float
    clock: Clock
    sleep: Sleep
    on_complete: OnComplete | None


def failure_text(exc: BaseException) -> str:
    """What is recorded for a failed job: the exception's class name if it passes the rule of the
    guards (one implementation, ``engine_reasons.is_class_name``), else ``Exception``."""
    return class_name(exc)


def _log(level: int, message: str, job: Job, error: BaseException | None = None) -> None:
    fields: dict[str, Any] = {"job_id": str(job.id), "kind": job.kind, "attempts": job.attempts}
    if error is not None:
        fields["error_class"] = failure_text(error)
    logger.log(level, message, extra={"fields": fields})  # never exc_info: it walks __context__


def _positive(name: str, value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise InvalidJob(f"{name} must be a number above 0")
    return float(value)


async def _call(handler: Handler, job: Job) -> None:
    await handler(job)


async def _heartbeats(cfg: _Config, job: Job) -> None:
    """Extend the lease until it is lost (returns) or the task is cancelled."""
    while True:
        await cfg.sleep(cfg.heartbeat_seconds)
        try:
            async with cfg.connect() as conn:
                await jobs.heartbeat(conn, job, cfg.lease_seconds, clock=cfg.clock)
        except LeaseLost:
            _log(logging.WARNING, "lease lost", job)
            return
        except Exception as exc:  # the database may be briefly away; the next beat may succeed
            _log(logging.WARNING, "heartbeat failed", job, exc)


async def _complete(cfg: _Config, job: Job) -> None:
    """Complete the job and run the hook in one transaction. A hook that raised leaves the job
    failed (new transaction) with the hook error's class name."""
    hook_error: Exception | None = None
    try:
        async with cfg.connect() as conn, conn.transaction():
            await jobs.complete(conn, job, clock=cfg.clock)
            if cfg.on_complete is not None:
                try:
                    await cfg.on_complete(conn, job)
                except Exception as exc:
                    hook_error = exc
                    raise
            await job_costs.record(conn, job, "succeeded", cfg.clock)  # last: locks a shared row
    except Exception:
        if hook_error is None:
            raise
    if hook_error is not None:
        _log(logging.WARNING, "completion hook failed", job, hook_error)
        await _fail(cfg, job, failure_text(hook_error))


async def _fail(cfg: _Config, job: Job, error: str, retry_after: int | None = None) -> None:
    async with cfg.connect() as conn, conn.transaction():
        await jobs.fail(conn, job, error, retry_after=retry_after, clock=cfg.clock)
        await job_costs.record(conn, job, "failed", cfg.clock)


async def _finish(
    cfg: _Config, job: Job, error: str | None, retry_after: int | None = None
) -> None:
    """Complete the job (``error`` None) or fail it; a lost lease or outage leaves it to expiry."""
    try:
        if error is None:
            await _complete(cfg, job)
        else:
            await _fail(cfg, job, error, retry_after)
    except LeaseLost:
        _log(logging.WARNING, "lease lost before the job was recorded", job)
    except Exception as exc:
        _log(logging.ERROR, "job outcome not recorded", job, exc)


async def _process(cfg: _Config, job: Job) -> None:
    handler = cfg.handlers.get(job.kind)
    if handler is None:
        _log(logging.WARNING, "no handler", job)
        await _finish(cfg, job, NO_HANDLER)
        return
    work = asyncio.create_task(_call(handler, job))
    beat = asyncio.create_task(_heartbeats(cfg, job))
    try:
        await asyncio.wait({work, beat}, return_when=asyncio.FIRST_COMPLETED)
        handler_ended = work.done()
    finally:  # also when this task is cancelled: nothing is left running, then it re-raises
        for task in (work, beat):
            task.cancel()
        await asyncio.gather(work, beat, return_exceptions=True)
    if not handler_ended:  # the heartbeat ended first: the lease is lost, the job is not ours
        return
    if guard_exceptions.cancelling() > 0:  # this runner is being cancelled: record nothing
        raise asyncio.CancelledError
    if work.cancelled():  # the handler raised CancelledError itself; this task was not cancelled
        error: BaseException | None = asyncio.CancelledError()
    else:
        error = work.exception()
    if error is not None and guard_exceptions.propagates(error, 0) and not work.cancelled():
        raise error  # a group holding KeyboardInterrupt or SystemExit: nothing is recorded
    if error is None:
        _log(logging.INFO, "job succeeded", job)
        await _finish(cfg, job, None)
    else:
        _log(logging.WARNING, "job failed", job, error)
        wait = error.retry_after if type(error) is RateLimited else None
        await _finish(cfg, job, failure_text(error), wait)


async def _idle(stop_event: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)


async def _serve(cfg: _Config, owner: str, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        job: Job | None = None
        try:
            async with cfg.connect() as conn:
                job = await jobs.lease(conn, owner, cfg.kinds, cfg.lease_seconds, clock=cfg.clock)
        except Exception as exc:  # database unavailable: wait and try again
            logger.warning("lease failed", extra={"fields": {"error_class": failure_text(exc)}})
        if job is None:
            await _idle(stop_event, cfg.poll_seconds)
        else:
            await _process(cfg, job)


async def run(
    connect: Connect,
    handlers: Mapping[str, Handler],
    stop_event: asyncio.Event,
    *,
    worker_id: str | None = None,
    kinds: Collection[str] | None = None,
    concurrency: int = 1,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    heartbeat_seconds: float | None = None,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    clock: Clock = utc_now,
    sleep: Sleep = asyncio.sleep,
    on_complete: OnComplete | None = None,
) -> None:
    """Work jobs until ``stop_event`` is set (see the module text).

    ``connect`` gives a connection per call (for example ``Database.connection``). ``kinds``
    limits what is leased; None leases every kind, so a kind without a handler is failed visibly.
    ``heartbeat_seconds`` defaults to a third of ``lease_seconds``.
    """
    if type(concurrency) is not int or concurrency < 1:
        raise ValueError("concurrency must be an integer of at least 1")
    lease = float(check_lease_seconds(lease_seconds).total_seconds())
    beat = lease / 3
    if heartbeat_seconds is not None:
        beat = _positive("heartbeat_seconds", heartbeat_seconds)
    if beat >= lease:
        raise InvalidJob("heartbeat_seconds must be shorter than lease_seconds")
    cfg = _Config(
        connect=connect,
        handlers=dict(handlers),
        kinds=None if kinds is None else list(kinds),
        lease_seconds=lease,
        heartbeat_seconds=beat,
        poll_seconds=_positive("poll_seconds", poll_seconds),
        clock=clock,
        sleep=sleep,
        on_complete=on_complete,
    )
    base = worker_id if worker_id is not None else f"worker-{uuid4()}"
    try:
        async with asyncio.TaskGroup() as group:
            for index in range(concurrency):
                group.create_task(_serve(cfg, f"{base}-{index}", stop_event))
    except BaseExceptionGroup as caught:
        for member in caught.exceptions:  # the TaskGroup wraps what a runner raised
            if not isinstance(member, asyncio.CancelledError) and guard_exceptions.propagates(
                member, 0
            ):
                raise member from None
        raise
