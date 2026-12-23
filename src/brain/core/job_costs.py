"""Job time per source: one row of totals per source, job kind and outcome (M12-21).

``record`` adds one attempt, in the caller's transaction: the one that completes or fails the job,
as its last statement (the row that concurrent workers share is locked only until the commit, and
always after the ``jobs`` row). A rolled back transaction counts nothing.

The time is the clock at the end minus the leased job's ``updated_at`` (the lease time: heartbeats
change the row, not that object), never below 0. A payload without a canonical ``source_id``, or
one that names no source of the catalog, is not counted.

The record is never the reason a job fails: it runs in a savepoint and an error is logged by class
name with the job's kind. Attempts whose lease was lost or expired, or whose worker was cancelled
or killed, are not recorded: their end is not known.
"""

from __future__ import annotations

import logging
from typing import Any, Final, Literal
from uuid import UUID

import psycopg

from brain.core.engine_counts import class_name
from brain.core.job_types import Clock, Job, read_clock

Outcome = Literal["succeeded", "failed"]

_ADD: Final = (
    "INSERT INTO job_costs AS c (source_id, kind, outcome, attempts, seconds) "
    "SELECT id, %(kind)s, %(outcome)s, 1, %(seconds)s FROM sources WHERE id = %(source_id)s "
    "ON CONFLICT (source_id, kind, outcome) DO UPDATE "
    "SET attempts = c.attempts + 1, seconds = c.seconds + EXCLUDED.seconds"
)

logger = logging.getLogger(__name__)


def _source_of(job: Job) -> UUID | None:
    """The source the payload names, if it names one as a canonical UUID string."""
    value = job.payload.get("source_id")
    if type(value) is not str:
        return None
    try:
        source_id = UUID(value)
    except ValueError:
        return None
    return source_id if str(source_id) == value else None


async def record(
    conn: psycopg.AsyncConnection[Any], job: Job, outcome: Outcome, clock: Clock
) -> None:
    """Add this attempt of ``job``, which has just ended with ``outcome``."""
    try:
        source_id = _source_of(job)
        if source_id is None:
            return
        seconds = max(0.0, (read_clock(clock) - job.updated_at).total_seconds())
        params = {"source_id": source_id, "kind": job.kind, "outcome": outcome, "seconds": seconds}
        async with conn.transaction():  # a savepoint: the job's outcome commits without it
            await conn.execute(_ADD, params)
    except Exception as error:
        fields = {"error_class": class_name(error), "kind": job.kind}
        logger.warning("job cost not recorded", extra={"fields": fields})
