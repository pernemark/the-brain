"""The job worker: lease jobs, dispatch them by kind to handlers, complete or fail them.

``run(connect, handlers, stop_event)`` starts ``concurrency`` runners (default 1: one handler at a
time), and one more when ``extra_kinds`` names the kinds for it (the engine: ``sync``, so that a
long job of one source does not hold up the syncs of the others). Each runner loops:
``jobs.lease`` (any kind, or only ``kinds``), run the job's handler,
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

Stopping: when ``stop_event`` is set no new job is leased, also not by a runner that was waiting
for its turn or for a connection; jobs already leased are run and are completed or failed first,
then ``run`` returns. Cancelling ``run`` is different: ``CancelledError``
is never swallowed. The handlers and heartbeats are cancelled and awaited, then it is re-raised. The
worker does not call ``fail`` for a cancelled job (the database may be gone at shutdown, and the
attempt is already counted): the job stays ``running`` and is leased again when its lease expires.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Collection, Mapping
from contextlib import suppress
from uuid import uuid4

from brain.core import guard_exceptions, jobs
from brain.core.job_types import Clock, InvalidJob, Job, check_lease_seconds, utc_now
from brain.core.worker_job import (
    NO_HANDLER,
    Config,
    Connect,
    Handler,
    OnComplete,
    Sleep,
    failure_text,
    process,
)

__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_POLL_SECONDS",
    "NO_HANDLER",
    "Connect",
    "Handler",
    "OnComplete",
    "Sleep",
    "failure_text",
    "run",
]

DEFAULT_LEASE_SECONDS = 60.0
DEFAULT_POLL_SECONDS = 1.0

logger = logging.getLogger(__name__)


def _positive(name: str, value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise InvalidJob(f"{name} must be a number above 0")
    return float(value)


async def _idle(stop_event: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)


async def _serve(
    cfg: Config,
    owner: str,
    stop_event: asyncio.Event,
    kinds: Collection[str] | None,
    turn: asyncio.Lock,
    per_source: bool,
) -> None:
    while not stop_event.is_set():
        job: Job | None = None
        try:
            # One runner of this process leases at a time, so that two never pass the check of
            # one source together; none holds a connection while it waits for its turn.
            async with turn, cfg.connect() as conn:
                # Looked at again: the stop may have come during the wait for either of the two.
                if not stop_event.is_set():
                    job = await jobs.lease(
                        conn,
                        owner,
                        kinds,
                        cfg.lease_seconds,
                        clock=cfg.clock,
                        per_source=per_source,
                    )
        except Exception as exc:  # database unavailable: wait and try again
            logger.warning("lease failed", extra={"fields": {"error_class": failure_text(exc)}})
        if job is None:
            await _idle(stop_event, cfg.poll_seconds)
        else:
            await process(cfg, job)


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
    extra_kinds: Collection[str] | None = None,
    per_source: bool = False,
) -> None:
    """Work jobs until ``stop_event`` is set (see the module text).

    ``connect`` gives a connection per call (for example ``Database.connection``). ``kinds``
    limits what is leased; None leases every kind, so a kind without a handler is failed visibly.
    ``heartbeat_seconds`` defaults to a third of ``lease_seconds``. ``extra_kinds`` starts one
    runner more than ``concurrency``, which leases these kinds only. ``per_source`` is the rule of
    ``jobs.lease``: one source, one job.
    """
    if type(concurrency) is not int or concurrency < 1:
        raise ValueError("concurrency must be an integer of at least 1")
    lease = float(check_lease_seconds(lease_seconds).total_seconds())
    beat = lease / 3
    if heartbeat_seconds is not None:
        beat = _positive("heartbeat_seconds", heartbeat_seconds)
    if beat >= lease:
        raise InvalidJob("heartbeat_seconds must be shorter than lease_seconds")
    cfg = Config(
        connect=connect,
        handlers=dict(handlers),
        lease_seconds=lease,
        heartbeat_seconds=beat,
        poll_seconds=_positive("poll_seconds", poll_seconds),
        clock=clock,
        sleep=sleep,
        on_complete=on_complete,
    )
    base = worker_id if worker_id is not None else f"worker-{uuid4()}"
    wanted = [None if kinds is None else list(kinds)] * concurrency
    if extra_kinds is not None:
        wanted.append(list(extra_kinds))
    turn = asyncio.Lock()
    try:
        async with asyncio.TaskGroup() as group:
            for index, own in enumerate(wanted):
                runner = _serve(cfg, f"{base}-{index}", stop_event, own, turn, per_source)
                group.create_task(runner)
    except BaseExceptionGroup as caught:
        for member in caught.exceptions:  # the TaskGroup wraps what a runner raised
            if not isinstance(member, asyncio.CancelledError) and guard_exceptions.propagates(
                member, 0
            ):
                raise member from None
        raise
