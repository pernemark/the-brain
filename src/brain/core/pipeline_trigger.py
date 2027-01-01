"""The pipeline trigger: the job each pipeline kind gets for a run, and the payload it carries.

``enqueue_after_run`` enqueues, for each kind, one job for an ended run with the key
``pipeline:<kind>:<run id>`` (the first enqueue of a key wins, so a retried reconcile that reuses
its run row adds nothing). The core calls it in the transaction that marks the run ``succeeded``
or, for the last attempt of a job that left an item without its new content or a question open at a
rate limit, ``failed`` (``brain.core.engine_finish``), and the worker calls it for the followers of
a kind in the transaction that completes that kind's job. The payload is exactly
``{"source_id", "run_id"}``: two canonical lower-case UUIDs, nothing a connector chose.

``trigger_payload`` is the one parser for it, and every pipeline handler uses it (a binding rule,
see ``brain.core.job_registry``). It refuses with fixed text that holds no payload value.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.core import jobs
from brain.core.job_types import Clock, InvalidJob, Job, utc_now

SOURCE_ID = "source_id"
RUN_ID = "run_id"
_REFUSED = "the job is not a run trigger"


@dataclass(frozen=True, slots=True)
class RunTrigger:
    source_id: UUID
    run_id: UUID


def trigger_key(kind: str, run_id: UUID) -> str:
    return f"pipeline:{kind}:{run_id}"


def _canonical(value: object) -> UUID:
    if type(value) is not str:
        raise InvalidJob(_REFUSED)
    try:
        found = UUID(value)
    except ValueError:
        raise InvalidJob(_REFUSED) from None
    if str(found) != value:
        raise InvalidJob(_REFUSED)
    return found


def trigger_payload(job: Job) -> RunTrigger:
    """The run a pipeline job is for; ``InvalidJob`` for any other payload."""
    payload = job.payload
    if type(payload) is not dict or set(payload) != {SOURCE_ID, RUN_ID}:
        raise InvalidJob(_REFUSED)
    return RunTrigger(_canonical(payload[SOURCE_ID]), _canonical(payload[RUN_ID]))


async def enqueue_after_run(
    conn: psycopg.AsyncConnection[Any],
    kinds: Iterable[str],
    source_id: UUID,
    run_id: UUID,
    *,
    clock: Clock = utc_now,
) -> None:
    """One job per kind for this run, due now; a key that exists is left as it is."""
    payload = {SOURCE_ID: str(source_id), RUN_ID: str(run_id)}
    for kind in kinds:
        await jobs.enqueue(conn, kind, payload, trigger_key(kind, run_id), clock=clock)
