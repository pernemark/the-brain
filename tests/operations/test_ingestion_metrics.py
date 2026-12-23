"""Ingestion lag per source and run kind (M12-2 criteria 1 to 4, 6, 9 and 10). Real PostgreSQL;
synthetic rows; an injected clock. Every exported value is computed here from the seeded rows.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core.pipeline_trigger import trigger_key
from brain.extraction import extract_job
from brain.operations import ingestion_metrics as im
from brain.search import code_index_job, index_job
from tests.operations.support import (
    NOW,
    UNAVAILABLE_BODY,
    AConn,
    CountingConnections,
    build,
    job,
    operator,
    source,
)
from tests.operations.test_catalog_metrics import exported, labels

pytestmark = pytest.mark.anyio

H = timedelta(hours=1)
M = timedelta(minutes=1)
SINCE = NOW - timedelta(seconds=86_400)
NAMES = (im.OBSERVED, im.LAG, im.LAG_MAX, im.CODE_LAG, im.WAITING)


async def add_run(
    conn: AConn,
    source_id: UUID,
    started: datetime,
    finished: datetime | None = None,
    *,
    kind: str = "incremental",
    status: str = "succeeded",
    extract: str | None = None,
    index: str | None = None,
    code: str | None = None,
    extract_end: datetime | None = None,
    index_end: datetime | None = None,
    code_end: datetime | None = None,
) -> UUID:
    """A run and its pipeline jobs: each job given a state, completed at its ``*_end``."""
    if status != "running" and finished is None:
        finished = started + M
    cursor = await conn.execute(
        "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (source_id, kind, started, finished, status),
    )
    row = await cursor.fetchone()
    assert row is not None
    run_id = UUID(str(row[0]))
    wanted = (
        ("extract", extract, extract_end),
        ("index", index, index_end),
        ("code_index", code, code_end),
    )
    for job_kind, state, end in wanted:
        if state is None:
            continue
        done = end or started + 2 * M
        await job(
            conn,
            job_kind,
            state,
            done,
            key=trigger_key(job_kind, run_id),
            created_at=done,
            payload={"source_id": str(source_id), "run_id": str(run_id)},
        )
    return run_id


async def scrape(db_url: str, aconn: AConn) -> dict[Any, float]:
    await operator(aconn)
    harness = build(db_url)
    response = await harness.get(harness.token())
    assert response.status_code == 200
    return {k: v for k, v in exported(response.text).items() if k[0] in NAMES}


def key(name: str, source_id: UUID, kind: str = "incremental", connector: str = "web") -> Any:
    return (name, labels(source_id=str(source_id), connector_type=connector, kind=kind))


def of(found: dict[Any, float], name: str, source_id: UUID) -> list[float]:
    return [v for k, v in found.items() if k[0] == name and ("source_id", str(source_id)) in k[1]]


def test_the_job_kinds_are_those_of_the_pipeline() -> None:
    assert (im.EXTRACT_JOB, im.INDEX_JOB, im.CODE_INDEX_JOB) == (
        extract_job.JOB_KIND,
        index_job.JOB_KIND,
        code_index_job.JOB_KIND,
    )


async def test_observed_is_the_start_of_the_latest_started_successful_run(
    db_url: str, aconn: AConn
) -> None:
    a = await source(aconn, "web", "synthetic-a")
    for kind in ("backfill", "incremental", "reconcile"):
        # The overlapping pair: the first starts earlier and finishes last.
        await add_run(aconn, a, NOW - 10 * H, NOW - 1 * H, kind=kind)
        await add_run(aconn, a, NOW - 9 * H, NOW - 8 * H, kind=kind)
        await add_run(aconn, a, NOW - 2 * H, kind=kind, status="failed")
        await add_run(aconn, a, NOW - 1 * H, kind=kind, status="running")
    b = await source(aconn, "web", "synthetic-b")
    await add_run(aconn, b, NOW - 100 * H, kind="reconcile")  # older than the window
    await add_run(aconn, b, NOW - 2 * H, kind="backfill", status="failed")
    found = await scrape(db_url, aconn)
    observed = {k: v for k, v in found.items() if k[0] == im.OBSERVED}
    assert observed == {
        **{
            key(im.OBSERVED, a, kind): (NOW - 9 * H).timestamp()
            for kind in ("backfill", "incremental", "reconcile")
        },
        key(im.OBSERVED, b, "reconcile"): (NOW - 100 * H).timestamp(),
    }


async def test_lag_is_of_the_latest_started_run_and_max_of_all_in_the_window(
    db_url: str, aconn: AConn
) -> None:
    a = await source(aconn, "web", "synthetic-a")
    jobs: dict[str, Any] = {"extract": "succeeded", "index": "succeeded"}
    # (start, run finish, index end): the latest started run finishes before an earlier one.
    for started, finished, indexed in (
        (SINCE, SINCE + M, SINCE + 90 * M),  # at the window's edge: counted, the greatest
        (NOW - 5 * H, NOW - 1 * H, NOW - 5 * H + 40 * M),
        (NOW - 4 * H, NOW - 3 * H, NOW - 4 * H + 7 * M),  # the latest started
    ):
        await add_run(aconn, a, started, finished, index_end=indexed, **jobs)
    before = SINCE - timedelta(seconds=1)
    await add_run(aconn, a, before, index_end=before + 20 * H, **jobs)  # outside the window
    await add_run(aconn, a, NOW - 3 * H, extract="succeeded", index="running")  # no lag yet
    found = await scrape(db_url, aconn)
    assert found[key(im.LAG, a)] == (7 * M).total_seconds()
    assert found[key(im.LAG_MAX, a)] == (90 * M).total_seconds()

    b = await source(aconn, "web", "synthetic-b")
    for state in ("queued", "running", "failed", "dead"):
        await add_run(aconn, b, NOW - 2 * H, extract="succeeded", index=state)
    found = await scrape(db_url, aconn)
    assert of(found, im.LAG, b) == of(found, im.LAG_MAX, b) == []


async def test_a_job_completed_before_the_run_started_is_zero_lag(
    db_url: str, aconn: AConn
) -> None:
    a = await source(aconn, "web", "synthetic-a")
    await add_run(aconn, a, NOW - H, index="succeeded", index_end=NOW - 2 * H)
    found = await scrape(db_url, aconn)
    assert found[key(im.LAG, a)] == 0


async def test_code_lag_comes_from_the_code_index_job_only(db_url: str, aconn: AConn) -> None:
    a = await source(aconn, "github", "synthetic-a")
    b = await source(aconn, "github", "synthetic-b")
    await add_run(
        aconn,
        a,
        NOW - 3 * H,
        extract="succeeded",
        index="succeeded",
        index_end=NOW - 3 * H + 50 * M,
        code="succeeded",
        code_end=NOW - 3 * H + 11 * M,
    )
    # The latest run has no finished code job: the latest run that has one gives the value.
    await add_run(aconn, a, NOW - 2 * H, code="running")
    await add_run(aconn, b, NOW - 2 * H, extract="succeeded", index="succeeded")
    found = await scrape(db_url, aconn)
    assert found[key(im.CODE_LAG, a, connector="github")] == (11 * M).total_seconds()
    assert of(found, im.CODE_LAG, b) == []
    assert of(found, im.WAITING, a) == []  # a code job alone never makes a run wait


DONE: dict[str, Any] = {"extract": "succeeded", "index": "succeeded"}
# The runs of one source each, and the start of the earliest waiting run (None: none waits).
WAITING: dict[str, tuple[list[dict[str, Any]], timedelta | None]] = {
    "extract queued": ([{"ago": 3 * H, "extract": "queued"}], 3 * H),
    "extract dead": ([{"ago": 3 * H, "extract": "dead"}], 3 * H),
    "index running": ([{"ago": 3 * H, "extract": "succeeded", "index": "running"}], 3 * H),
    "index failed with a retry": (
        [{"ago": 3 * H, "extract": "succeeded", "index": "failed"}],
        3 * H,
    ),
    "all succeeded": ([{"ago": 3 * H, **DONE}], None),
    "job rows gone": ([{"ago": 3 * H}], None),
    "dead index covered by a later run": (
        [{"ago": 3 * H, "extract": "succeeded", "index": "dead"}, {"ago": 2 * H, **DONE}],
        None,
    ),
    "covered by a run that finished at the same time": (
        [
            {"ago": 3 * H, "end": H, "index": "dead"},
            {"ago": 2 * H, "end": H, **DONE},
        ],
        None,
    ),
    "not covered by a run that started later but finished earlier": (
        [{"ago": 5 * H, "end": H, "index": "dead"}, {"ago": 4 * H, "end": 3 * H, **DONE}],
        5 * H,
    ),
    "covered by a run that started before the window": (
        [{"ago": 3 * H, "index": "dead"}, {"ago": 30 * H, "end": H, **DONE}],
        None,
    ),
    "not covered by a run whose index job is not done": (
        [{"ago": 3 * H, "index": "dead"}, {"ago": 2 * H, "index": "running"}],
        3 * H,
    ),
    "the earliest of the runs that no run covers": (
        [
            {"ago": 9 * H, "index": "dead"},
            {"ago": 8 * H, **DONE},
            {"ago": 6 * H, "extract": "queued"},
            {"ago": 5 * H, "extract": "dead"},
        ],
        6 * H,
    ),
    "waiting run outside the window": ([{"ago": 25 * H, "extract": "dead"}], None),
    "a failed run": ([{"ago": 3 * H, "status": "failed", "extract": "dead"}], None),
}


async def test_waiting_age_is_that_of_the_earliest_run_no_index_job_covers(
    db_url: str, aconn: AConn
) -> None:
    ids = {}
    for name, (runs, _) in WAITING.items():
        ids[name] = await source(aconn, "web", f"synthetic-{name}")
        for spec in runs:
            values = dict(spec)
            started = NOW - values.pop("ago")
            end = values.pop("end", None)
            finished = None if end is None else NOW - end
            await add_run(aconn, ids[name], started, finished, **values)
    found = await scrape(db_url, aconn)
    ages = {name: of(found, im.WAITING, ids[name]) for name in WAITING}
    assert ages == {
        name: [] if age is None else [age.total_seconds()] for name, (_, age) in WAITING.items()
    }


async def test_a_covering_run_of_another_source_covers_nothing(db_url: str, aconn: AConn) -> None:
    a = await source(aconn, "web", "synthetic-a")
    b = await source(aconn, "web", "synthetic-b")
    await add_run(aconn, a, NOW - 3 * H, index="dead")
    await add_run(aconn, b, NOW - 2 * H, **DONE)
    found = await scrape(db_url, aconn)
    assert found[key(im.WAITING, a)] == (3 * H).total_seconds()


async def test_each_run_kind_has_its_own_values(db_url: str, aconn: AConn) -> None:
    a = await source(aconn, "web", "synthetic-a")
    await add_run(aconn, a, NOW - 3 * H, kind="incremental", index="dead")
    await add_run(aconn, a, NOW - 4 * H, kind="reconcile", index="dead")
    found = await scrape(db_url, aconn)
    assert found[key(im.WAITING, a, "incremental")] == (3 * H).total_seconds()
    assert found[key(im.WAITING, a, "reconcile")] == (4 * H).total_seconds()


async def test_a_disabled_or_removed_source_has_no_sample(db_url: str, aconn: AConn) -> None:
    on = await source(aconn, "web", "synthetic-on")
    off = await source(aconn, "web", "synthetic-off", enabled=False)
    removed = await source(aconn, "web", "synthetic-removed", enabled=False)
    await aconn.execute("UPDATE sources SET removed_at = %s WHERE id = %s", (NOW, removed))
    for source_id in (on, off, removed):
        await add_run(aconn, source_id, NOW - 3 * H, code="succeeded", **DONE)
        await add_run(aconn, source_id, NOW - 2 * H, extract="dead")
    found = await scrape(db_url, aconn)
    assert {k[0] for k in found} == set(NAMES)  # the control: all five families are there
    for name in NAMES:
        assert of(found, name, on)
        assert of(found, name, off) == of(found, name, removed) == []


class Faulty:
    """A connection on which the query holding ``marker`` fails."""

    def __init__(self, inner: Any, marker: str) -> None:
        self._inner = inner
        self._marker = marker

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if self._marker in str(query):
            return await self._inner.execute("SELECT 1/0")
        return await self._inner.execute(query, params)


@pytest.mark.parametrize("query", im.QUERIES, ids=["observed", "window", "covered"])
async def test_an_error_in_a_query_gives_the_fixed_503(
    db_url: str, aconn: AConn, query: str
) -> None:
    a = await source(aconn, "web", "synthetic-a")
    await add_run(aconn, a, NOW - 3 * H, extract="dead")  # so the covering query runs
    await operator(aconn)
    faults: list[str] = []

    def wrap(conn: AConn) -> Faulty:
        faults.append(query)
        return Faulty(conn, query)

    harness = build(db_url, connections=CountingConnections(db_url, wrap=wrap))
    response = await harness.get(harness.token())
    assert faults
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
