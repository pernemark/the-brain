"""The engine: the handlers of the ``sync`` and ``reconcile`` jobs, the worker that runs them and
the scheduler, and the pool rule that keeps them from starving each other (M02-9 4, M02-10 10).

Pool budget. A handler holds its batch connection and, while it stores an object, a second one for
the content ledger row, and the worker's heartbeat takes a third for one statement. So the worker
runs at most ``BRAIN_DATABASE_POOL_MAX // 2`` handlers at once: ``BRAIN_WORKER_CONCURRENCY`` above
that, or a pool of fewer than two connections, is refused at start-up with a fixed-text error naming
the setting (a settings check, not a semaphore). The worker leases only the kinds it has a handler
for (the core's and the registered pipeline kinds, ``brain.core.job_registry``), so a job of
another kind is never leased and never spends an attempt. The composition root passes its
registrations as ``extra``; a registry error is raised before anything is leased.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from brain.config import Settings
from brain.core import ingest, job_registry, maintenance, reconcile, scheduler, worker
from brain.core.connector_api import registered_types
from brain.core.engine_env import Env
from brain.core.engine_errors import PoolTooSmall
from brain.core.engine_pipeline import followers_hook
from brain.core.job_registry import JobHandler, JobRegistry
from brain.core.job_types import Clock
from brain.permissions.evaluator import freshness_from_settings

SYNC = scheduler.SYNC
RECONCILE = scheduler.RECONCILE


def check_pool(settings: Settings) -> int:
    """The number of handlers the pool serves, or ``PoolTooSmall`` when the settings need more."""
    if settings.database_pool_max < 2:
        raise PoolTooSmall("BRAIN_DATABASE_POOL_MAX")
    if settings.worker_concurrency > settings.database_pool_max // 2:
        raise PoolTooSmall("BRAIN_WORKER_CONCURRENCY")
    return settings.worker_concurrency


def handlers(env: Env, *, after_run: tuple[str, ...] = ()) -> dict[str, worker.Handler]:
    async def run_sync(job: Any) -> None:
        await ingest.sync(env, job, after_run=after_run)

    async def run_reconcile(job: Any) -> None:
        await reconcile.reconcile(env, job, after_run=after_run)

    return {SYNC: run_sync, RECONCILE: run_reconcile}


def build_registry(env: Env, extra: tuple[JobHandler, ...]) -> JobRegistry:
    """The core's handlers and ``extra``, bound together; ``InvalidRegistration`` if they clash."""
    after_run = tuple(sorted(e.kind for e in extra if e.after == job_registry.AFTER_RUN))
    return job_registry.build(handlers(env, after_run=after_run), extra)


async def run_worker(
    env: Env,
    stop_event: asyncio.Event,
    *,
    extra: Iterable[JobHandler] = (),
    clock: Clock | None = None,
    **options: Any,
) -> None:
    """Work the core's jobs and those of ``extra`` until ``stop_event`` is set. The queue's clock is
    the engine's own unless a test gives another (the leases and retry times only)."""
    registry = build_registry(env, tuple(extra))
    concurrency = check_pool(env.settings)
    await worker.run(
        env.connect,
        registry.handlers,
        stop_event,
        kinds=tuple(registry.handlers),
        concurrency=concurrency,
        clock=clock or env.clock,
        on_complete=followers_hook(registry, env.clock),
        **options,
    )


async def serve(env: Env, stop_event: asyncio.Event, *, extra: Iterable[JobHandler] = ()) -> None:
    """The scheduler, the worker and the queue maintenance (``maintenance``), together."""
    registrations = tuple(extra)
    build_registry(env, registrations)  # a bad registration is raised before anything starts
    check_pool(env.settings)
    async with asyncio.TaskGroup() as group:
        group.create_task(
            scheduler.run(
                env.connect,
                freshness_from_settings(env.settings),
                stop_event,
                tick_seconds=env.settings.scheduler_tick_seconds,
                overrides=set(env.settings.permission_freshness),
                registered=registered_types(),
                clock=env.clock,
            )
        )
        group.create_task(run_worker(env, stop_event, extra=registrations))
        group.create_task(maintenance.run(env.connect, env.settings, stop_event, clock=env.clock))
