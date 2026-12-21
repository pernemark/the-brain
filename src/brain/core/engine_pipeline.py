"""The worker's hook that enqueues the followers of a pipeline kind (M04-11 criterion 11).

When a pipeline job of kind ``K`` completes, one job per kind registered after ``K`` is enqueued
for the same run, in the transaction that completes the job (``worker.run(..., on_complete=...)``),
so the followers exist if and only if the completion committed.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core import pipeline_trigger
from brain.core.job_registry import JobRegistry
from brain.core.job_types import Clock, Job
from brain.core.worker import OnComplete


def followers_hook(registry: JobRegistry, clock: Clock) -> OnComplete:
    async def enqueue_followers(conn: psycopg.AsyncConnection[Any], job: Job) -> None:
        kinds = registry.followers(job.kind)
        if not kinds:
            return
        run = pipeline_trigger.trigger_payload(job)
        await pipeline_trigger.enqueue_after_run(
            conn, kinds, run.source_id, run.run_id, clock=clock
        )

    return enqueue_followers
