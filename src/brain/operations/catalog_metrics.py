"""The operator metrics read from the catalog at scrape time (M12-1 decisions 5, 7 and 9).

Every query runs on the scrape's connection, inside its read-only snapshot
(``brain.operations.read_snapshot``), after the operator check of that scrape has passed
(``brain.operations.operator_access``). Operator data is operator-wide: an operator sees every
source's id, connector type and counts, whatever the read entitlement of its service identity.

What leaves, as labels: ``source_id`` (the UUID in canonical form), ``connector_type`` (escaped
by the renderer), ``kind`` (the run kind from its CHECK set, or the job kind), ``status`` and
``state`` (from their CHECK sets) and ``enabled``. Never a source name, configuration, schedule,
payload, idempotency key, lease owner, ``last_error`` or ``error_class``: the only use of
``error_class`` is the fixed test for ``RunAbandoned``, so a class name a connector chose never
reaches a label. Values are counts, ages in seconds and UNIX timestamps.

Cost: run metrics count only runs started in the window (``BRAIN_OPERATOR_RUN_WINDOW_SECONDS``),
read per source through ``sync_runs_source_idx`` (a ``LATERAL`` per source), and the last success
of each source and run kind is the latest-started successful run through
``sync_runs_source_kind_idx``, read backwards with ``LIMIT 1``. ``jobs`` is counted in full;
M12-9's retention bounds it. A removed source (``sources.removed_at``) is a disabled source here:
it is counted with ``enabled="false"`` and its runs stay listed. The queries read ``sources``,
``sync_runs`` and ``jobs`` only (``service_identities`` is read by the operator check), never the
item, content, count, evidence or binding tables.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from brain.operations.exposition_calc import Family
from brain.operations.metric_samples import Sample
from brain.operations.read_snapshot import Connection

RUN_KINDS: Final = ("backfill", "incremental", "reconcile")
RUN_STATUSES: Final = frozenset({"running", "succeeded", "failed"})
JOB_STATES: Final = frozenset({"queued", "running", "succeeded", "failed", "dead"})
ABANDONED: Final = "RunAbandoned"

SYNC_RUNS: Final = "brain_sync_runs"
RUNS_ABANDONED: Final = "brain_sync_runs_abandoned"
LAST_SUCCESS: Final = "brain_sync_run_last_success_timestamp_seconds"
RUNNING_OLDEST: Final = "brain_sync_runs_running_oldest_age_seconds"
JOBS: Final = "brain_jobs"
JOBS_OLDEST_DUE: Final = "brain_jobs_oldest_due_age_seconds"
SOURCES: Final = "brain_sources"
SCRAPE_DURATION: Final = "brain_operator_scrape_duration_seconds"

FAMILIES: Final = (
    Family(SYNC_RUNS, "gauge", "Sync runs started in the window, by status."),
    Family(RUNS_ABANDONED, "gauge", "Sync runs started in the window and swept as abandoned."),
    Family(LAST_SUCCESS, "gauge", "Finish time of the most recently started successful run."),
    Family(RUNNING_OLDEST, "gauge", "Age of the oldest running run started in the window."),
    Family(JOBS, "gauge", "Jobs by kind and state."),
    Family(JOBS_OLDEST_DUE, "gauge", "Age of the oldest due queued or failed job, by kind."),
    Family(SOURCES, "gauge", "Sources by connector type and enabled flag."),
    Family(SCRAPE_DURATION, "gauge", "Time the last successful catalog read took."),
)

_RUNS: Final = (
    "SELECT s.id, s.connector_type, r.kind, r.status, r.runs, r.abandoned, r.oldest_running "
    "FROM sources s CROSS JOIN LATERAL ("
    " SELECT kind, status, count(*) AS runs,"
    " count(*) FILTER (WHERE status = 'failed' AND counts->>'error_class' = %(abandoned)s)"
    " AS abandoned,"
    " min(started_at) FILTER (WHERE status = 'running') AS oldest_running"
    " FROM sync_runs WHERE source_id = s.id AND started_at >= %(since)s"
    " GROUP BY kind, status) r"
)
_LAST_SUCCESS: Final = (
    "SELECT s.id, s.connector_type, k.kind, l.finished_at "
    "FROM sources s CROSS JOIN unnest(%(kinds)s::text[]) AS k(kind) CROSS JOIN LATERAL ("
    " SELECT finished_at FROM sync_runs"
    " WHERE source_id = s.id AND kind = k.kind AND status = 'succeeded'"
    " ORDER BY started_at DESC LIMIT 1) l"
)
_JOBS: Final = "SELECT kind, state, count(*) FROM jobs GROUP BY kind, state"
_JOBS_DUE: Final = (
    "SELECT kind, min(run_after) FROM jobs"
    " WHERE state IN ('queued', 'failed') AND run_after <= %(now)s GROUP BY kind"
)
_SOURCES: Final = "SELECT connector_type, enabled, count(*) FROM sources GROUP BY 1, 2"
RUN_QUERIES: Final = (_RUNS, _LAST_SUCCESS)


class CatalogValueRefused(Exception):
    """A catalog value is outside what a label may hold (fail closed: the scrape is 503)."""


def text_value(value: object) -> str:
    if type(value) is not str or not value:
        raise CatalogValueRefused("a catalog value is not a non-empty string")
    return value


def source_value(value: object) -> str:
    if type(value) is not UUID:
        raise CatalogValueRefused("a source id is not a UUID")
    return str(value)


def member_value(value: object, allowed: frozenset[str] | tuple[str, ...]) -> str:
    if type(value) is not str or value not in allowed:
        raise CatalogValueRefused("a catalog value is outside its fixed set")
    return value


def age_seconds(now: datetime, then: object) -> float:
    if not isinstance(then, datetime):
        raise CatalogValueRefused("a catalog time is not a timestamp")
    return max(0.0, (now - then).total_seconds())


async def query_rows(conn: Connection, query: str, params: dict[str, Any]) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(query, params)
    return [tuple(row) for row in await cursor.fetchall()]


async def _run_samples(conn: Connection, now: datetime, since: datetime) -> list[Sample]:
    found: list[Sample] = []
    oldest: dict[tuple[tuple[str, str], ...], float] = {}
    rows = await query_rows(conn, _RUNS, {"since": since, "abandoned": ABANDONED})
    for source_id, connector, kind, status, runs, abandoned, started in rows:
        pair = (("source_id", source_value(source_id)), ("connector_type", text_value(connector)))
        labels = (*pair, ("kind", member_value(kind, RUN_KINDS)))
        found.append((SYNC_RUNS, (*labels, ("status", member_value(status, RUN_STATUSES))), runs))
        if status == "failed":
            found.append((RUNS_ABANDONED, labels, abandoned))
        if started is not None:
            # One age per source: its oldest running run, whatever the kind.
            age = age_seconds(
                now, started
            )  # the floor at 0 is age_seconds' alone, not a default here
            oldest[pair] = max(age, oldest.get(pair, age))
    found.extend((RUNNING_OLDEST, pair, age) for pair, age in oldest.items())
    return found


async def _last_success(conn: Connection) -> list[Sample]:
    found: list[Sample] = []
    for source_id, connector, kind, finished in await query_rows(
        conn, _LAST_SUCCESS, {"kinds": list(RUN_KINDS)}
    ):
        if not isinstance(finished, datetime):
            raise CatalogValueRefused("a catalog time is not a timestamp")
        labels = (
            ("source_id", source_value(source_id)),
            ("connector_type", text_value(connector)),
            ("kind", member_value(kind, RUN_KINDS)),
        )
        found.append((LAST_SUCCESS, labels, finished.timestamp()))
    return found


async def _job_samples(conn: Connection, now: datetime) -> list[Sample]:
    found: list[Sample] = []
    for kind, state, count in await query_rows(conn, _JOBS, {}):
        labels = (("kind", text_value(kind)), ("state", member_value(state, JOB_STATES)))
        found.append((JOBS, labels, count))
    for kind, oldest in await query_rows(conn, _JOBS_DUE, {"now": now}):
        found.append((JOBS_OLDEST_DUE, (("kind", text_value(kind)),), age_seconds(now, oldest)))
    return found


async def _source_samples(conn: Connection) -> list[Sample]:
    found: list[Sample] = []
    for connector, enabled, count in await query_rows(conn, _SOURCES, {}):
        if type(enabled) is not bool:
            raise CatalogValueRefused("a source's enabled flag is not a boolean")
        labels = (
            ("connector_type", text_value(connector)),
            ("enabled", "true" if enabled else "false"),
        )
        found.append((SOURCES, labels, count))
    return found


async def catalog_samples(conn: Connection, now: datetime, window_seconds: int) -> Sequence[Sample]:
    """Every catalog sample, read on ``conn`` (already inside the scrape's snapshot) at ``now``."""
    since = now - timedelta(seconds=window_seconds)
    return (
        *await _run_samples(conn, now, since),
        *await _last_success(conn),
        *await _job_samples(conn, now),
        *await _source_samples(conn),
    )
