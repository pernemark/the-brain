"""How a sync or reconcile run ends: ``succeeded`` with its pipeline triggers, or ``failed``.

``succeed`` marks the run ``succeeded`` and enqueues one job per ``after_run`` kind in one
transaction (``brain.core.pipeline_trigger``): both commit or neither does, so a trigger never
exists without its succeeded run, and a succeeded run never lacks its triggers. If that transaction
raises, nothing of it is kept, the run is recorded ``failed`` with the error's class name (best
effort, as for every failure) and the error is raised again, so the job fails and is retried.
``fail`` is that best-effort write for a run that failed in its own work: a failure of the write is
logged by class name and swallowed, so the original error is the one raised.

Fencing (M12-9): both writes name the attempt that owns the run (``runs.finish`` is fenced). A
``failed`` write the run's row refuses (the stale-run sweep or a later attempt got there first) is
logged as ``run not owned`` (run id only) and ignored. A ``succeeded`` write it refuses raises
``RunAbandoned`` inside the transaction, so the triggers are rolled back with it: a swept run never
triggers.

Both writes add the bytes the attempt fetched and has not yet written (M12-21): after a ``succeed``
that rolls back, ``fail`` adds them once.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from uuid import UUID

from brain.core import pipeline_trigger
from brain.core.catalog import runs
from brain.core.engine_counts import ERROR_CLASS, class_name
from brain.core.engine_env import Env
from brain.core.engine_errors import RunAbandoned
from brain.core.item_reads import FetchMeter
from brain.core.job_types import read_clock

logger = logging.getLogger(__name__)


async def fail(
    env: Env,
    run_id: UUID,
    counts: Mapping[str, int | str],
    *,
    job_attempt: int,
    meter: FetchMeter,
) -> None:
    try:
        fetched = meter.pending
        async with env.connect() as conn:
            owned = await runs.finish(
                conn,
                run_id,
                "failed",
                counts,
                read_clock(env.clock),
                job_attempt=job_attempt,
                fetched_bytes=fetched,
            )
            if owned:
                meter.wrote(fetched)
        if not owned:
            logger.warning(
                "run not owned",
                extra={"fields": {"run_id": str(run_id), "error_class": RunAbandoned.__name__}},
            )
    except Exception as error:  # the run row is a record: keep the original failure
        logger.warning("run not finished", extra={"fields": {"error_class": class_name(error)}})


async def succeed(
    env: Env,
    source_id: UUID,
    run_id: UUID,
    counts: Mapping[str, int | str],
    after_run: tuple[str, ...],
    *,
    job_attempt: int,
    meter: FetchMeter,
) -> None:
    fetched = meter.pending
    try:
        async with env.connect() as conn, conn.transaction():
            owned = await runs.finish(
                conn,
                run_id,
                "succeeded",
                counts,
                read_clock(env.clock),
                job_attempt=job_attempt,
                fetched_bytes=fetched,
            )
            if not owned:
                raise RunAbandoned()
            await pipeline_trigger.enqueue_after_run(
                conn, after_run, source_id, run_id, clock=env.clock
            )
    except Exception as error:  # rolled back: the bytes are still pending
        await fail(
            env,
            run_id,
            {**counts, ERROR_CLASS: class_name(error)},
            job_attempt=job_attempt,
            meter=meter,
        )
        raise
    meter.wrote(fetched)
