"""How a sync or reconcile run ends: ``succeeded`` with its pipeline triggers, or ``failed``.

``succeed`` marks the run ``succeeded`` and enqueues one job per ``after_run`` kind in one
transaction (``brain.core.pipeline_trigger``): both commit or neither does, so a trigger never
exists without the end of its run, and a succeeded run never lacks its triggers. If that transaction
raises, nothing of it is kept, the run is recorded ``failed`` with the error's class name (best
effort, as for every failure) and the error is raised again, so the job fails and is retried.
``fail`` is that best-effort write for a run that failed in its own work: a failure of the write is
logged by class name and swallowed, so the original error is the one raised.

Fencing (M12-9): both writes name the attempt that owns the run (``runs.finish`` is fenced). A
``failed`` write the run's row refuses (the stale-run sweep or a later attempt got there first) is
logged as ``run not owned`` (run id only) and ignored. A ``succeeded`` write it refuses raises
``RunAbandoned``. Neither enqueues anything then: a swept run never triggers.

**The failed runs that trigger** (``kinds_after_failure``): the last attempt of a job that leaves an
item without its new content (``docs/work/M12-95.md`` decision 4), or, a reconcile, with a question
that a rate limit left open (``docs/work/M12-127.md``), whatever its error is. While the content
store refuses one object for good, or the limit meets an open question every time, no run of the
source succeeds, and what the runs did store would never be extracted. Only the last attempt, since
the attempts of a reconcile share a run and so the keys of its triggers; the counts are that
attempt's alone. They commit with the ``failed`` run, if the attempt still owns it.

Both writes add the bytes the attempt fetched and has not yet written (M12-21): after a ``succeed``
that rolls back, ``fail`` adds them once.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from uuid import UUID

from brain.core import pipeline_trigger
from brain.core.catalog import runs
from brain.core.engine_counts import ERROR_CLASS, LEFT_OPEN, Counts, class_name
from brain.core.engine_env import Env
from brain.core.engine_errors import RunAbandoned
from brain.core.item_reads import FetchMeter
from brain.core.job_types import Job, read_clock
from brain.core.store_refusals import NOT_STORED

logger = logging.getLogger(__name__)


def kinds_after_failure(job: Job, totals: Counts, after_run: tuple[str, ...]) -> tuple[str, ...]:
    """The kinds that ``fail`` enqueues: all, for the last attempt of a job that ends with an item
    whose content was not stored or whose question a limit left open; else none."""
    last = job.attempts >= job.max_attempts
    return after_run if last and (totals.get(NOT_STORED) or totals.get(LEFT_OPEN)) else ()


async def _finish(
    env: Env,
    source_id: UUID,
    run_id: UUID,
    status: str,
    counts: Mapping[str, int | str],
    kinds: tuple[str, ...],
    job_attempt: int,
    meter: FetchMeter,
) -> bool:
    """The run's end and its triggers in one transaction; nothing (False) if the run is not this
    attempt's any more."""
    fetched = meter.pending
    async with env.connect() as conn, conn.transaction():
        owned = await runs.finish(
            conn,
            run_id,
            status,
            counts,
            read_clock(env.clock),
            job_attempt=job_attempt,
            fetched_bytes=fetched,
        )
        if owned and kinds:
            await pipeline_trigger.enqueue_after_run(
                conn, kinds, source_id, run_id, clock=env.clock
            )
    if owned:
        meter.wrote(fetched)
    return owned


async def fail(
    env: Env,
    source_id: UUID,
    run_id: UUID,
    counts: Mapping[str, int | str],
    kinds: tuple[str, ...] = (),
    *,
    job_attempt: int,
    meter: FetchMeter,
) -> None:
    try:
        owned = await _finish(env, source_id, run_id, "failed", counts, kinds, job_attempt, meter)
        if not owned:
            logger.warning(
                "run not owned",
                extra={"fields": {"run_id": str(run_id), "error_class": RunAbandoned.__name__}},
            )
    except Exception as error:  # the run row is a record: keep the original failure
        logger.warning("run not finished", extra={"fields": {"error_class": class_name(error)}})
        if kinds:  # rolled back with the triggers: the run is recorded without them
            await fail(env, source_id, run_id, counts, job_attempt=job_attempt, meter=meter)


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
    try:
        if not await _finish(
            env, source_id, run_id, "succeeded", counts, after_run, job_attempt, meter
        ):
            raise RunAbandoned()
    except Exception as error:  # rolled back: the bytes are still pending
        await fail(
            env,
            source_id,
            run_id,
            {**counts, ERROR_CLASS: class_name(error)},
            job_attempt=job_attempt,
            meter=meter,
        )
        raise
