"""Ingestion lag per source and run kind, read at scrape time (M12-2, ``docs/work/M12-2.md``).

The time of a change at a source is not known, so lag is measured from the start of a run: a
change made before a run started has been observed when that run ends. Only enabled sources have
samples (a removed source is never enabled). Every query runs on the scrape's connection, inside
its snapshot, after the operator check.

A **waiting** run is a successful run in the window whose ``extract`` or ``index`` job exists and
is not ``succeeded``, unless a run of the source that finished at or after it has a succeeded
``index`` job (the jobs follow the catalog, so that later job covered it). A run with neither job
row is not waiting. An ``index`` job deferred by a rebuild ends ``succeeded``, so it counts here as
done and the values read low.

What leaves: the source id, the connector type, the run kind, and times and durations. Never a
name, job key, payload or error.

Cost: runs are read through the indexes on ``sync_runs`` (a ``LATERAL`` per source) and each job of
a run through the unique key built from the run id. The covering runs are looked up only for
sources with a run whose jobs are not done, from that source's retained succeeded ``index`` jobs
(``jobs_kind_source_due_idx``) to ``sync_runs`` by primary key: a covering run may have started
before the window.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from brain.core.pipeline_trigger import trigger_key
from brain.operations.catalog_metrics import (
    RUN_KINDS,
    CatalogValueRefused,
    age_seconds,
    member_value,
    query_rows,
    source_value,
    text_value,
)
from brain.operations.exposition_calc import Family
from brain.operations.metric_samples import Labels, Sample
from brain.operations.read_snapshot import Connection

# The pipeline's job kinds; a test ties each to the ``JOB_KIND`` of its module.
EXTRACT_JOB: Final = "extract"
INDEX_JOB: Final = "index"
CODE_INDEX_JOB: Final = "code_index"

OBSERVED: Final = "brain_ingestion_observed_timestamp_seconds"
LAG: Final = "brain_ingestion_lag_seconds"
LAG_MAX: Final = "brain_ingestion_lag_max_seconds"
CODE_LAG: Final = "brain_ingestion_code_lag_seconds"
WAITING: Final = "brain_ingestion_waiting_age_seconds"

FAMILIES: Final = (
    Family(OBSERVED, "gauge", "Start time of the most recently started successful run."),
    Family(LAG, "gauge", "Run start to index job end, latest indexed run in the window."),
    Family(LAG_MAX, "gauge", "Greatest run start to index job end in the window."),
    Family(CODE_LAG, "gauge", "Run start to code index job end, latest such run in the window."),
    Family(WAITING, "gauge", "Age of the oldest run in the window still waiting to be indexed."),
)

_OBSERVED: Final = (
    "SELECT s.id, s.connector_type, k.kind, l.started_at "
    "FROM sources s CROSS JOIN unnest(%(kinds)s::text[]) AS k(kind) CROSS JOIN LATERAL ("
    " SELECT started_at FROM sync_runs"
    " WHERE source_id = s.id AND kind = k.kind AND status = 'succeeded'"
    " ORDER BY started_at DESC LIMIT 1) l"
    " WHERE s.enabled"
)
# One row per source and kind with a successful run in the window: the latest and greatest lag,
# the latest code lag, and the start and finish of each run whose jobs are not done. ``OFFSET 0``
# keeps the runs a per-source index read (flattened, the planner may scan ``sync_runs``), and
# ``LIMIT 1`` each job look-up a probe of the unique key, never a join over ``jobs``.
_WINDOW: Final = (
    "SELECT s.id, s.connector_type, r.kind,"
    " (array_agg(r.lag ORDER BY r.started_at DESC) FILTER (WHERE r.lag IS NOT NULL))[1],"
    " max(r.lag),"
    " (array_agg(r.code_lag ORDER BY r.started_at DESC) FILTER (WHERE r.code_lag IS NOT NULL))[1],"
    " array_agg(r.started_at ORDER BY r.id) FILTER (WHERE r.pending),"
    " array_agg(r.finished_at ORDER BY r.id) FILTER (WHERE r.pending) "
    "FROM sources s CROSS JOIN LATERAL ("
    " SELECT y.id, y.kind, y.started_at, y.finished_at,"
    " CASE WHEN i.state = 'succeeded' THEN"
    " GREATEST(EXTRACT(EPOCH FROM i.updated_at - y.started_at), 0)::float8 END AS lag,"
    " CASE WHEN c.state = 'succeeded' THEN"
    " GREATEST(EXTRACT(EPOCH FROM c.updated_at - y.started_at), 0)::float8 END AS code_lag,"
    " COALESCE(e.state <> 'succeeded', false) OR COALESCE(i.state <> 'succeeded', false)"
    " AS pending"
    " FROM sync_runs y"
    " LEFT JOIN LATERAL (SELECT state FROM jobs"
    " WHERE idempotency_key = %(extract)s::text || y.id::text LIMIT 1) e ON true"
    " LEFT JOIN LATERAL (SELECT state, updated_at FROM jobs"
    " WHERE idempotency_key = %(index)s::text || y.id::text LIMIT 1) i ON true"
    " LEFT JOIN LATERAL (SELECT state, updated_at FROM jobs"
    " WHERE idempotency_key = %(code)s::text || y.id::text LIMIT 1) c ON true"
    " WHERE y.source_id = s.id AND y.started_at >= %(since)s AND y.status = 'succeeded'"
    " OFFSET 0) r "
    "WHERE s.enabled GROUP BY s.id, r.kind"
)
# The latest finish of a run of each given source whose ``index`` job succeeded.
_COVERED: Final = (
    "SELECT s.id, c.finished_at FROM unnest(%(sources)s::uuid[]) AS s(id) CROSS JOIN LATERAL ("
    " SELECT max(r.finished_at) AS finished_at FROM jobs j CROSS JOIN LATERAL ("
    "  SELECT finished_at FROM sync_runs"
    "  WHERE id = (j.payload->>'run_id')::uuid AND source_id = s.id LIMIT 1) r"
    " WHERE j.kind = %(kind)s AND j.payload->>'source_id' = s.id::text AND j.state = 'succeeded'"
    " AND j.idempotency_key = %(index)s::text || (j.payload->>'run_id')) c"
)
QUERIES: Final = (_OBSERVED, _WINDOW, _COVERED)


@dataclass(frozen=True)
class _Pending:
    """The runs of one source and kind whose jobs are not done, as (start, finish)."""

    source_id: UUID
    labels: Labels
    runs: tuple[tuple[datetime, datetime], ...]


def _prefix(job_kind: str) -> str:
    """The idempotency key of a run's job of ``job_kind``, up to the run id."""
    return trigger_key(job_kind, UUID(int=0)).removesuffix(str(UUID(int=0)))


def query_params(since: datetime, sources: Sequence[UUID]) -> dict[str, Any]:
    """The parameters of every query of ``QUERIES``."""
    return {
        "kinds": list(RUN_KINDS),
        "since": since,
        "sources": list(sources),
        "kind": INDEX_JOB,
        "extract": _prefix(EXTRACT_JOB),
        "index": _prefix(INDEX_JOB),
        "code": _prefix(CODE_INDEX_JOB),
    }


def _labels(source_id: object, connector: object, kind: object) -> Labels:
    return (
        ("source_id", source_value(source_id)),
        ("connector_type", text_value(connector)),
        ("kind", member_value(kind, RUN_KINDS)),
    )


def _time(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise CatalogValueRefused("a catalog time is not a timestamp")
    return value


def _seconds(value: object) -> float:
    if type(value) is not float:
        raise CatalogValueRefused("a catalog duration is not a number")
    return value


async def ingestion_samples(
    conn: Connection, now: datetime, window_seconds: int
) -> Sequence[Sample]:
    """Every ingestion sample, read on ``conn`` (inside the scrape's snapshot) at ``now``."""
    since = now - timedelta(seconds=window_seconds)
    found: list[Sample] = []
    for source_id, connector, kind, started in await query_rows(
        conn, _OBSERVED, query_params(since, ())
    ):
        found.append((OBSERVED, _labels(source_id, connector, kind), _time(started).timestamp()))
    waiting: list[_Pending] = []
    rows = await query_rows(conn, _WINDOW, query_params(since, ()))
    for source_id, connector, kind, lag, greatest, code_lag, starts, finishes in rows:
        labels = _labels(source_id, connector, kind)
        for name, value in ((LAG, lag), (LAG_MAX, greatest), (CODE_LAG, code_lag)):
            if value is not None:
                found.append((name, labels, _seconds(value)))
        if starts is not None:
            runs = tuple(zip(map(_time, starts), map(_time, finishes), strict=True))
            waiting.append(_Pending(source_id, labels, runs))
    found.extend(await _waiting_samples(conn, now, since, waiting))
    return found


async def _waiting_samples(
    conn: Connection, now: datetime, since: datetime, waiting: Sequence[_Pending]
) -> list[Sample]:
    """The age of the earliest run of each source and kind that no later index job covers."""
    if not waiting:
        return []
    sources = sorted({pending.source_id for pending in waiting})
    covered: dict[UUID, datetime] = {}
    for source_id, finished in await query_rows(conn, _COVERED, query_params(since, sources)):
        if finished is not None:
            covered[source_id] = _time(finished)
    found: list[Sample] = []
    for pending in waiting:
        frontier = covered.get(pending.source_id)
        starts = [
            started for started, finished in pending.runs if frontier is None or finished > frontier
        ]
        if starts:
            found.append((WAITING, pending.labels, age_seconds(now, min(starts))))
    return found
