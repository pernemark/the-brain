"""The engine: the handlers of the ``sync`` and ``reconcile`` jobs, the worker that runs them and
the scheduler, and the pool rule that keeps them from starving each other (M02-9 4, M02-10 10).

Pool budget. A handler holds its batch connection and, while it stores an object, a second one for
the content ledger row, and the worker's heartbeat takes a third for one statement. So the worker
runs at most ``BRAIN_DATABASE_POOL_MAX // 2`` handlers at once: ``BRAIN_WORKER_CONCURRENCY`` above
that, or a pool of fewer than two connections, is refused at start-up with a fixed-text error naming
the setting (a settings check, not a semaphore). The worker leases only the kinds it has a handler
for, so a job of another kind is never leased and never spends an attempt.
"""

from __future__ import annotations

import asyncio
from typing import Any

from brain.config import Settings
from brain.core import ingest, reconcile, scheduler, worker
from brain.core.connector_api import registered_types
from brain.core.engine_env import Env
from brain.core.engine_errors import PoolTooSmall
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


def handlers(env: Env) -> dict[str, worker.Handler]:
    async def run_sync(job: Any) -> None:
        await ingest.sync(env, job)

    async def run_reconcile(job: Any) -> None:
        await reconcile.reconcile(env, job)

    return {SYNC: run_sync, RECONCILE: run_reconcile}


async def run_worker(
    env: Env, stop_event: asyncio.Event, *, clock: Clock | None = None, **options: Any
) -> None:
    """Work ``sync`` and ``reconcile`` jobs until ``stop_event`` is set. The queue's clock is the
    engine's own unless a test gives another (the leases and retry times only)."""
    concurrency = check_pool(env.settings)
    mapping = handlers(env)
    await worker.run(
        env.connect,
        mapping,
        stop_event,
        kinds=tuple(mapping),
        concurrency=concurrency,
        clock=clock or env.clock,
        **options,
    )


async def serve(env: Env, stop_event: asyncio.Event) -> None:
    """The scheduler and the worker, together."""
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
        group.create_task(run_worker(env, stop_event))
