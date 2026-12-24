"""The metrics read from the catalog (M12-1 criterion 4, decision 5). Real PostgreSQL; synthetic.

Every exported value is compared with the value computed here from the seeded rows, with an
injected clock: three sources of two connector types (one disabled), runs of each kind and status
inside and outside the window, an abandoned run and one with a connector-chosen error class,
running runs, an overlapping pair of successful runs, and jobs of four kinds in every state.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.operations import catalog_metrics as cm
from tests.operations.exposition_grammar import parse
from tests.operations.support import NOW, AConn, build, job, operator, run, source

pytestmark = pytest.mark.anyio

WINDOW = 86_400
SINCE = NOW - timedelta(seconds=WINDOW)
H = timedelta(hours=1)
Key = tuple[str, frozenset[tuple[str, str]]]


@dataclass(frozen=True)
class Run:
    source: str
    kind: str
    status: str
    started: datetime
    finished: datetime | None = None
    error_class: str | None = None


@dataclass(frozen=True)
class Job:
    kind: str
    state: str
    run_after: datetime
    created_at: datetime


SOURCES = {"a": ("web", True), "b": ("web", False), "c": ("files", True)}
RUNS = [
    Run("a", "backfill", "succeeded", NOW - 2 * H),
    Run("a", "incremental", "failed", NOW - 3 * H, error_class="RunAbandoned"),
    Run("a", "incremental", "failed", NOW - 4 * H, error_class="ConnectorChoseError"),
    Run("a", "incremental", "succeeded", NOW - 30 * H),  # outside the window
    Run("a", "reconcile", "running", NOW - 1 * H),
    Run("a", "reconcile", "running", NOW - 5 * H),
    Run("a", "backfill", "running", NOW - 6 * H),
    Run("a", "incremental", "succeeded", SINCE),  # exactly at the boundary: counted
    Run("a", "incremental", "failed", SINCE - timedelta(seconds=1), error_class="RunAbandoned"),
    Run("a", "reconcile", "running", NOW - 50 * H),  # running, outside the window
    # The overlapping pair: X starts first and finishes last; Y starts later and finishes earlier.
    Run("c", "incremental", "succeeded", NOW - 10 * H, NOW - 1 * H),
    Run("c", "incremental", "succeeded", NOW - 9 * H, NOW - 8 * H),
    Run("c", "reconcile", "failed", NOW - 7 * H, error_class="RunAbandoned"),
    Run("c", "reconcile", "succeeded", NOW - 70 * H),
    Run("b", "backfill", "failed", NOW - 48 * H),
    Run("b", "backfill", "succeeded", NOW - 100 * H),
]
JOB_KINDS = ("sync", "reconcile", "extract", "index")
STATES = ("queued", "running", "succeeded", "failed", "dead")
NOT_DUE_KIND = "purge"


def jobs() -> list[Job]:
    found: list[Job] = []
    for i, kind in enumerate(JOB_KINDS):
        for j, state in enumerate(STATES):
            due = NOW - timedelta(minutes=10 * (i + 1) + j)
            # created_at is far from run_after, so an age from created_at is a different number.
            found.append(Job(kind, state, due, due - 7 * H))
            found.append(Job(kind, state, NOW + H, NOW - 9 * H))  # not yet due
    found.append(Job("index", "queued", NOW, NOW - 2 * H))  # due exactly now
    # A kind with queued and failed jobs, none due yet (and a due one in a state never counted).
    found.append(Job(NOT_DUE_KIND, "queued", NOW + H, NOW - H))
    found.append(Job(NOT_DUE_KIND, "failed", NOW + 2 * H, NOW - H))
    found.append(Job(NOT_DUE_KIND, "dead", NOW - 3 * H, NOW - 4 * H))
    return found


def finished(r: Run) -> datetime | None:
    if r.status == "running":
        return None
    return r.finished or r.started + timedelta(minutes=1)


async def seed(conn: AConn) -> dict[str, UUID]:
    ids = {}
    for key, (connector, enabled) in SOURCES.items():
        ids[key] = await source(conn, connector, f"synthetic-{key}", enabled=enabled)
    for r in RUNS:
        counts = {} if r.error_class is None else {"error_class": r.error_class}
        await run(conn, ids[r.source], r.kind, r.status, r.started, finished(r), counts=counts)
    for n, j in enumerate(jobs()):
        await job(conn, j.kind, j.state, j.run_after, key=f"job-{n}", created_at=j.created_at)
    return ids


def labels(**values: str) -> frozenset[tuple[str, str]]:
    return frozenset(values.items())


def expected(ids: dict[str, UUID]) -> dict[Key, float]:
    out: dict[Key, float] = {}

    def pair(key: str) -> dict[str, str]:
        return {"source_id": str(ids[key]), "connector_type": SOURCES[key][0]}

    inside = [r for r in RUNS if r.started >= SINCE]
    for (src, kind, status), n in Counter((r.source, r.kind, r.status) for r in inside).items():
        out[(cm.SYNC_RUNS, labels(**pair(src), kind=kind, status=status))] = n
        if status == "failed":
            abandoned = [
                r
                for r in inside
                if (r.source, r.kind, r.status) == (src, kind, "failed")
                and r.error_class == "RunAbandoned"
            ]
            out[(cm.RUNS_ABANDONED, labels(**pair(src), kind=kind))] = len(abandoned)
    for src in SOURCES:
        running = [r.started for r in inside if r.source == src and r.status == "running"]
        if running:
            out[(cm.RUNNING_OLDEST, labels(**pair(src)))] = (NOW - min(running)).total_seconds()
        for kind in cm.RUN_KINDS:
            done = [r for r in RUNS if (r.source, r.kind, r.status) == (src, kind, "succeeded")]
            if done:
                latest = max(done, key=lambda r: r.started)
                end = finished(latest)
                assert end is not None
                out[(cm.LAST_SUCCESS, labels(**pair(src), kind=kind))] = end.timestamp()
    all_jobs = jobs()
    for (kind, state), n in Counter((j.kind, j.state) for j in all_jobs).items():
        out[(cm.JOBS, labels(kind=kind, state=state))] = n
    for kind in JOB_KINDS:
        due = [
            j.run_after
            for j in all_jobs
            if j.kind == kind and j.state in ("queued", "failed") and j.run_after <= NOW
        ]
        out[(cm.JOBS_OLDEST_DUE, labels(kind=kind))] = (NOW - min(due)).total_seconds()
    for (connector, enabled), n in Counter(SOURCES.values()).items():
        out[(cm.SOURCES, labels(connector_type=connector, enabled=str(enabled).lower()))] = n
    return out


def exported(body: str) -> dict[Key, float]:
    found: dict[Key, float] = {}
    for family in parse(body).values():
        for name, values, value in family.samples:
            key = (name, frozenset(values.items()))
            assert key not in found
            found[key] = value
    return found


async def scrape(db_url: str, aconn: AConn, **changes: Any) -> str:
    await operator(aconn)
    harness = build(db_url, **changes)
    response = await harness.get(harness.token())
    assert response.status_code == 200
    return response.text


async def test_every_value_equals_the_count_of_the_seeded_rows(db_url: str, aconn: AConn) -> None:
    ids = await seed(aconn)
    found = exported(await scrape(db_url, aconn))
    duration = found.pop((cm.SCRAPE_DURATION, frozenset()))
    assert 0 <= duration < 10
    # The ingestion families (M12-2), the fetched bytes (M12-21) and the purge (M12-24) have their
    # own suites.
    own = ("brain_ingestion_", "brain_sync_fetched_", "brain_purge_")
    found = {k: v for k, v in found.items() if not k[0].startswith(own)}
    assert found == expected(ids)


async def test_the_window_boundary_is_inclusive(db_url: str, aconn: AConn) -> None:
    ids = await seed(aconn)
    found = exported(await scrape(db_url, aconn))
    a = {"source_id": str(ids["a"]), "connector_type": "web"}
    # Exactly at now - window: the succeeded incremental run is counted ...
    assert found[(cm.SYNC_RUNS, labels(**a, kind="incremental", status="succeeded"))] == 1
    # ... one second earlier: the abandoned run is not (one abandoned of two failed in the window).
    assert found[(cm.SYNC_RUNS, labels(**a, kind="incremental", status="failed"))] == 2
    assert found[(cm.RUNS_ABANDONED, labels(**a, kind="incremental"))] == 1
    # The run of source b outside the window leaves no run count for b at all.
    assert not [k for k in found if k[0] == cm.SYNC_RUNS and ("source_id", str(ids["b"])) in k[1]]


async def test_the_absent_families_are_absent(db_url: str, aconn: AConn) -> None:
    ids = await seed(aconn)
    found = exported(await scrape(db_url, aconn))
    c = {"source_id": str(ids["c"]), "connector_type": "files"}
    b = {"source_id": str(ids["b"]), "connector_type": "web"}
    assert (cm.LAST_SUCCESS, labels(**c, kind="backfill")) not in found  # never succeeded
    assert (cm.RUNNING_OLDEST, labels(**c)) not in found  # nothing running
    assert (cm.RUNNING_OLDEST, labels(**b)) not in found
    # A kind whose queued and failed jobs are all not yet due has counts but no due age.
    assert found[(cm.JOBS, labels(kind=NOT_DUE_KIND, state="queued"))] == 1
    assert (cm.JOBS_OLDEST_DUE, labels(kind=NOT_DUE_KIND)) not in found


async def test_an_empty_catalog_has_no_job_or_run_samples(db_url: str, aconn: AConn) -> None:
    families = parse(await scrape(db_url, aconn))
    assert set(families) == {cm.SCRAPE_DURATION, "brain_purge_policy_set"}


async def test_last_success_is_the_most_recently_started_successful_run(
    db_url: str, aconn: AConn
) -> None:
    ids = await seed(aconn)
    found = exported(await scrape(db_url, aconn))
    c = {"source_id": str(ids["c"]), "connector_type": "files"}
    y_finished = NOW - 8 * H  # B in the work file: started later, finished earlier
    assert found[(cm.LAST_SUCCESS, labels(**c, kind="incremental"))] == y_finished.timestamp()


async def test_due_age_is_measured_from_run_after(db_url: str, aconn: AConn) -> None:
    await seed(aconn)
    found = exported(await scrape(db_url, aconn))
    # sync: queued due 10 minutes ago, failed due 13 minutes ago; created_at is 7 h before those.
    assert found[(cm.JOBS_OLDEST_DUE, labels(kind="sync"))] == 13 * 60
    assert found[(cm.JOBS_OLDEST_DUE, labels(kind="index"))] == 43 * 60


async def test_a_shorter_window_counts_fewer_runs(db_url: str, aconn: AConn) -> None:
    ids = await seed(aconn)
    found = exported(await scrape(db_url, aconn, operator_run_window_seconds=3_600 * 2))
    a = {"source_id": str(ids["a"]), "connector_type": "web"}
    assert found[(cm.SYNC_RUNS, labels(**a, kind="reconcile", status="running"))] == 1
    assert found[(cm.SYNC_RUNS, labels(**a, kind="backfill", status="succeeded"))] == 1
    assert (cm.SYNC_RUNS, labels(**a, kind="incremental", status="failed")) not in found


async def test_a_running_run_started_after_now_has_age_exactly_zero(
    db_url: str, aconn: AConn
) -> None:
    # A clock behind the database's rows (or a skewed writer) never gives a negative age.
    a = await source(aconn, "web", "synthetic-a")
    await run(aconn, a, "reconcile", "running", NOW + H)
    found = exported(await scrape(db_url, aconn))
    pair = {"source_id": str(a), "connector_type": "web"}
    assert found[(cm.RUNNING_OLDEST, labels(**pair))] == 0
    assert found[(cm.SYNC_RUNS, labels(**pair, kind="reconcile", status="running"))] == 1
