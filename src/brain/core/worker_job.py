"""One leased job: run its handler under a heartbeat and record the outcome.

``brain.core.worker`` holds the runners and the rules (its module text describes them); this module
is what one runner does with one job.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

import psycopg

from brain.core import guard_exceptions, job_costs, jobs
from brain.core.connector_errors import RateLimited
from brain.core.engine_counts import class_name
from brain.core.job_types import Clock, Job, LeaseLost

Handler = Callable[[Job], Awaitable[None]]
Connect = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]
Sleep = Callable[[float], Awaitable[None]]
OnComplete = Callable[[psycopg.AsyncConnection[Any], Job], Awaitable[None]]

NO_HANDLER = "no handler"

logger = logging.getLogger("brain.core.worker")


@dataclass(frozen=True)
class Config:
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


def log(level: int, message: str, job: Job, error: BaseException | None = None) -> None:
    fields: dict[str, Any] = {"job_id": str(job.id), "kind": job.kind, "attempts": job.attempts}
    if error is not None:
        fields["error_class"] = failure_text(error)
    logger.log(level, message, extra={"fields": fields})  # never exc_info: it walks __context__


async def _call(handler: Handler, job: Job) -> None:
    await handler(job)


async def _heartbeats(cfg: Config, job: Job) -> None:
    """Extend the lease until it is lost (returns) or the task is cancelled."""
    while True:
        await cfg.sleep(cfg.heartbeat_seconds)
        try:
            async with cfg.connect() as conn:
                await jobs.heartbeat(conn, job, cfg.lease_seconds, clock=cfg.clock)
        except LeaseLost:
            log(logging.WARNING, "lease lost", job)
            return
        except Exception as exc:  # the database may be briefly away; the next beat may succeed
            log(logging.WARNING, "heartbeat failed", job, exc)


async def _complete(cfg: Config, job: Job) -> None:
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
        log(logging.WARNING, "completion hook failed", job, hook_error)
        await _fail(cfg, job, failure_text(hook_error))


async def _fail(cfg: Config, job: Job, error: str, retry_after: int | None = None) -> None:
    async with cfg.connect() as conn, conn.transaction():
        await jobs.fail(conn, job, error, retry_after=retry_after, clock=cfg.clock)
        await job_costs.record(conn, job, "failed", cfg.clock)


async def _finish(cfg: Config, job: Job, error: str | None, retry_after: int | None = None) -> None:
    """Complete the job (``error`` None) or fail it; a lost lease or outage leaves it to expiry."""
    try:
        if error is None:
            await _complete(cfg, job)
        else:
            await _fail(cfg, job, error, retry_after)
    except LeaseLost:
        log(logging.WARNING, "lease lost before the job was recorded", job)
    except Exception as exc:
        log(logging.ERROR, "job outcome not recorded", job, exc)


async def process(cfg: Config, job: Job) -> None:
    handler = cfg.handlers.get(job.kind)
    if handler is None:
        log(logging.WARNING, "no handler", job)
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
        log(logging.INFO, "job succeeded", job)
        await _finish(cfg, job, None)
    else:
        log(logging.WARNING, "job failed", job, error)
        wait = error.retry_after if type(error) is RateLimited else None
        await _finish(cfg, job, failure_text(error), wait)
