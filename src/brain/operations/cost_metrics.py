"""Job time and fetched bytes per source, read at scrape time (M12-21, ``docs/work/M12-21.md``).

The totals of ``job_costs`` (written by the job worker) and the bytes of the runs started in the
window. Every source that is not removed has its samples, disabled ones included: their cost was
real. Every query runs on the scrape's connection, inside its snapshot, after the operator check.

What leaves: the source id, the connector type, the kind (the job kind for attempts and seconds,
the run kind for bytes), the outcome as ``state``, and numbers. Never a name, job key, payload or
error.

Cost: ``job_costs`` has one row per source, kind and outcome. The runs are read per source through
``sync_runs_source_idx`` (a ``LATERAL``; ``OFFSET 0`` keeps the planner from flattening it into a
scan of ``sync_runs``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final

from brain.operations.catalog_metrics import (
    RUN_KINDS,
    CatalogValueRefused,
    member_value,
    query_rows,
    source_value,
    text_value,
)
from brain.operations.exposition_calc import Family
from brain.operations.metric_samples import Sample
from brain.operations.read_snapshot import Connection

ATTEMPTS: Final = "brain_job_attempts_total"
SECONDS: Final = "brain_job_attempt_seconds_total"
FETCHED: Final = "brain_sync_fetched_bytes"
OUTCOMES: Final = ("succeeded", "failed")

FAMILIES: Final = (
    Family(ATTEMPTS, "counter", "Ended job attempts, by job kind and outcome."),
    Family(SECONDS, "counter", "Time ended job attempts took, by job kind and outcome."),
    Family(FETCHED, "gauge", "Content bytes fetched by runs started in the window (run kind)."),
)

_COSTS: Final = (
    "SELECT s.id, s.connector_type, c.kind, c.outcome, c.attempts, c.seconds"
    " FROM job_costs c JOIN sources s ON s.id = c.source_id WHERE s.removed_at IS NULL"
)
BYTES_QUERY: Final = (
    "SELECT s.id, s.connector_type, r.kind, r.bytes FROM sources s CROSS JOIN LATERAL ("
    " SELECT kind, sum(fetched_bytes)::bigint AS bytes FROM sync_runs"
    " WHERE source_id = s.id AND started_at >= %(since)s GROUP BY kind OFFSET 0) r"
    " WHERE s.removed_at IS NULL"
)


def _pair(source_id: object, connector: object) -> tuple[tuple[str, str], tuple[str, str]]:
    return (("source_id", source_value(source_id)), ("connector_type", text_value(connector)))


def _number(value: object, kind: type[int] | type[float]) -> float | int:
    if type(value) is not kind:
        raise CatalogValueRefused("a catalog number is not of its column's type")
    return value


async def cost_samples(conn: Connection, now: datetime, window_seconds: int) -> Sequence[Sample]:
    """Every cost sample, read on ``conn`` (already inside the scrape's snapshot) at ``now``."""
    found: list[Sample] = []
    for source_id, connector, kind, outcome, attempts, seconds in await query_rows(
        conn, _COSTS, {}
    ):
        labels = (
            *_pair(source_id, connector),
            ("kind", text_value(kind)),
            ("state", member_value(outcome, OUTCOMES)),
        )
        found.append((ATTEMPTS, labels, _number(attempts, int)))
        found.append((SECONDS, labels, _number(seconds, float)))
    since = now - timedelta(seconds=window_seconds)
    for source_id, connector, kind, fetched in await query_rows(
        conn, BYTES_QUERY, {"since": since}
    ):
        labels_of_run = (*_pair(source_id, connector), ("kind", member_value(kind, RUN_KINDS)))
        found.append((FETCHED, labels_of_run, _number(fetched, int)))
    return found
