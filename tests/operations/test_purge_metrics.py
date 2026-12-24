"""The record of the last purge and its metrics (M12-24), with the real purge command over synthetic
items on real PostgreSQL, S3 and OpenSearch.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core import content_purge
from brain.core.catalog import purge as catalog
from brain.core.job_types import utc_now
from brain.operations import purge, purge_metrics
from brain.operations.catalog_metrics import CatalogValueRefused
from tests.operations import support
from tests.operations.purge_support import (
    CANARY,
    PurgeWorld,
    clear_environment,
    purge_world,
    rows_of,
)
from tests.operations.test_purge_command import command, due

pytestmark = pytest.mark.anyio

WINDOW_SECONDS = 2_592_000
COUNTS = (
    "due_deleted",
    "due_retired",
    "due_removed",
    "left_deleted",
    "left_retired",
    "left_removed",
)
READ = (
    f"SELECT started_at, finished_at, last_success_at, failed_steps, {', '.join(COUNTS)} "
    "FROM purge_record"
)


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


async def recorded(url: str) -> list[dict[str, Any]]:
    names = ("started_at", "finished_at", "last_success_at", "failed_steps", *COUNTS)
    return [dict(zip(names, row, strict=True)) for row in await rows_of(url, READ)]


async def counted(url: str) -> tuple[list[int], list[int]]:
    ((found),) = await recorded(url)
    return [found[n] for n in COUNTS[:3]], [found[n] for n in COUNTS[3:]]


async def database_now(url: str) -> datetime:
    ((now,),) = await rows_of(url, "SELECT clock_timestamp()")
    assert isinstance(now, datetime)
    return now


async def four_due(world: PurgeWorld) -> None:
    """Two items due as deleted, one as retired, one in a removed source; all with the canary."""
    world.put_canary("first")
    world.put_canary("second", collection="B")
    world.put_canary("kept", collection="A")
    world.put("gone", f"# {CANARY}\n\nBody {CANARY}.\n", other=True)
    await world.settle()
    world.hold.rig.backend.delete("first")
    world.hold.rig.backend.delete("second")
    await world.hold.rig.sync()
    await world.hold.retire("A")
    await world.remove_source(other=True)
    await world.expire()


@contextlib.asynccontextmanager
async def busy_and_broken(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    """A run in the body finds the first source busy and fails at the blobs."""

    async def fails(*_: object) -> int:
        raise RuntimeError(CANARY)

    with monkeypatch.context() as patched:
        patched.setattr(catalog, "LOCK_TIMEOUT", "200ms")
        patched.setattr(content_purge, "purge_blobs", fails)
        async with await world.hold.connect() as conn:
            await conn.execute("BEGIN")
            await conn.execute(
                "SELECT 1 FROM sync_checkpoints WHERE source_id = %s FOR UPDATE", (world.source(),)
            )
            yield
            await conn.execute("ROLLBACK")


# --- 1: a run is recorded ------------------------------------------------------------------------


async def test_a_run_is_recorded_by_the_databases_time(world: PurgeWorld) -> None:
    await four_due(world)
    before = await database_now(world.url)
    report = await world.purge(clock=lambda: utc_now() + timedelta(seconds=299))
    after = await database_now(world.url)
    assert report.problems == []
    ((found),) = await recorded(world.url)
    assert await counted(world.url) == ([2, 1, 1], [0, 0, 0])
    assert found["failed_steps"] == 0
    assert before <= found["started_at"] <= found["finished_at"] <= after
    assert found["last_success_at"] == found["finished_at"]

    await world.clean()  # nothing is due
    ((again),) = await recorded(world.url)
    assert await counted(world.url) == ([0, 0, 0], [0, 0, 0])
    assert again["finished_at"] > found["finished_at"]


async def test_an_item_inside_the_window_is_not_left(world: PurgeWorld) -> None:
    world.put_canary("old")
    world.put("new", "# New\n\nDeleted just now.\n")
    await world.settle()
    world.hold.rig.backend.delete("old")
    await world.hold.rig.sync()
    await world.expire()
    world.hold.rig.backend.delete("new")
    await world.hold.rig.sync()
    await world.clean()
    assert await counted(world.url) == ([1, 0, 0], [0, 0, 0])
    assert await world.rows(
        "SELECT deleted_at IS NOT NULL, title IS NOT NULL, current_revision_id IS NOT NULL "
        "FROM assets WHERE external_id = 'new'"
    ) == [(True, True, True)]


# --- 2: a failed run -----------------------------------------------------------------------------


async def test_a_failed_run_keeps_the_last_success(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await four_due(world)
    async with busy_and_broken(world, monkeypatch):
        report = await world.purge()
    assert [(p.step, p.busy) for p in report.problems] == [("items", True), ("blobs", False)]
    ((found),) = await recorded(world.url)
    assert found["failed_steps"] == 2
    assert found["last_success_at"] is None
    assert await counted(world.url) == ([2, 1, 1], [2, 1, 0])

    await world.clean()
    ((good),) = await recorded(world.url)
    assert good["last_success_at"] == good["finished_at"]
    assert await counted(world.url) == ([2, 1, 0], [0, 0, 0])

    async with busy_and_broken(world, monkeypatch):
        report = await world.purge()
    assert [p.step for p in report.problems] == ["blobs"]  # nothing of the source is due
    ((failed),) = await recorded(world.url)
    assert failed["failed_steps"] == 1
    assert failed["last_success_at"] == good["last_success_at"]
    assert failed["finished_at"] > good["finished_at"]


# --- 3: nothing recorded -------------------------------------------------------------------------


async def nothing_is_recorded_by(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dry run, no window, a wrong clock, a settings error, a second run, a killed run."""
    before = await recorded(world.url)

    await world.purge(dry_run=True)
    assert await recorded(world.url) == before

    with monkeypatch.context() as patched:
        clear_environment(patched, world)

        def run(*given: str, skew: int = 0) -> int:
            return purge.main(given, clock=lambda: utc_now() + timedelta(seconds=skew))

        assert await asyncio.to_thread(run, skew=3600) == 3
        patched.setenv("BRAIN_PURGE_RETENTION_SECONDS", "1")
        assert await asyncio.to_thread(run) == 2
        patched.delenv("BRAIN_PURGE_RETENTION_SECONDS")
        assert await asyncio.to_thread(run) == 3
    capsys.readouterr()
    assert await recorded(world.url) == before

    async with await world.hold.connect() as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (purge.RUN_LOCK,))
        with pytest.raises(purge.Refused):
            await world.purge()
        await conn.execute("SELECT pg_advisory_unlock(%s)", (purge.RUN_LOCK,))
    assert await recorded(world.url) == before

    await killed_while_it_runs(world)
    assert await recorded(world.url) == before


async def waiting_for_a_lock(world: PurgeWorld) -> bool:
    held = "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = %s"
    return bool(await world.rows(held, world.fields["database_name"]))


async def killed_while_it_runs(world: PurgeWorld) -> None:
    """The command as a process, killed while it waits inside the run."""
    async with await world.hold.connect() as conn:
        await conn.execute("BEGIN")
        await conn.execute("LOCK TABLE sync_checkpoints IN ACCESS EXCLUSIVE MODE")
        own = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")}
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "brain.operations.purge",
            env={**own, **world.environment()},
            cwd="/",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(60):
                while not await waiting_for_a_lock(world):
                    assert process.returncode is None
                    await asyncio.sleep(0.05)
        finally:
            process.kill()
            await process.wait()
        await conn.execute("ROLLBACK")


@pytest.mark.parametrize("earlier", [False, True], ids=["no-record", "with-a-record"])
async def test_what_records_nothing(
    world: PurgeWorld,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    earlier: bool,
) -> None:
    if earlier:
        await world.clean()
    await four_due(world)
    assert len(await recorded(world.url)) == int(earlier)
    await nothing_is_recorded_by(world, monkeypatch, capsys)


async def catalog_due(world: PurgeWorld) -> dict[str, int]:
    return (await world.purge(dry_run=True)).totals


# --- 4: the record fails -------------------------------------------------------------------------


async def test_a_record_that_cannot_be_written(world: PurgeWorld) -> None:
    await world.clean()
    before = await recorded(world.url)
    await four_due(world)
    await world.rows(
        "CREATE FUNCTION refuses() RETURNS trigger LANGUAGE plpgsql AS "
        f"$$ BEGIN RAISE EXCEPTION '{CANARY}'; END $$"
    )
    await world.rows(
        "CREATE TRIGGER refuses BEFORE INSERT ON purge_record EXECUTE FUNCTION refuses()"
    )
    code, out, log = await command(world)
    assert code == 1
    assert "failed: record (RaiseException)" in out.splitlines()
    assert "deleted: 2" in out.splitlines()
    assert CANARY not in out + log
    assert await recorded(world.url) == before
    assert await catalog_due(world) == {"removed": 0, "retired": 0, "deleted": 0}


@pytest.mark.parametrize("failing", [1, 2], ids=["at-the-start", "before-the-record"])
async def test_a_count_that_fails(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    """No record without both counts; the run goes on and says so."""
    await world.clean()
    before = await recorded(world.url)
    await four_due(world)
    real = catalog.count_due
    calls: list[int] = []

    async def counts(*given: Any) -> dict[str, int]:
        calls.append(1)
        if len(calls) == failing:
            raise RuntimeError(CANARY)
        return await real(*given)

    with monkeypatch.context() as patched:
        patched.setattr(catalog, "count_due", counts)
        report = await world.purge()
    assert [(p.step, p.error) for p in report.problems] == [("record", "RuntimeError")]
    assert report.totals["deleted"] == 2
    assert await recorded(world.url) == before


# --- 5: two runs at once -------------------------------------------------------------------------


async def test_the_record_is_written_under_the_runs_lock(world: PurgeWorld) -> None:
    """The first run is held at its write; a second is refused there too."""
    await four_due(world)
    async with await world.hold.connect() as conn:
        await conn.execute("BEGIN")
        await conn.execute("LOCK TABLE purge_record IN EXCLUSIVE MODE")
        first = asyncio.create_task(world.purge())
        async with asyncio.timeout(60):
            while not await waiting_for_a_lock(world):
                assert not first.done()
                await asyncio.sleep(0.05)
        try:
            with pytest.raises(purge.Refused):
                async with asyncio.timeout(20):
                    await world.purge()
        finally:
            await conn.execute("COMMIT")
    assert (await first).problems == []
    assert await counted(world.url) == ([2, 1, 1], [0, 0, 0])


# --- 6: the metrics ------------------------------------------------------------------------------


def purge_lines(body: str) -> list[str]:
    return [line for line in body.splitlines() if line.startswith("brain_purge")]


async def scrape(url: str, window: int | None) -> str:
    harness = support.build(url, purge_retention_seconds=window, operator_metrics_cache_seconds=0)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await support.operator(conn)
    response = await harness.get(harness.token())
    assert response.status_code == 200
    return response.text


def items(due_counts: list[int], left: list[int]) -> list[str]:
    kinds = ("deleted", "removed_source", "retired")
    by_kind = {"deleted": 0, "retired": 1, "removed_source": 2}
    return [
        f'brain_purge_items{{kind="{kind}",state="{state}"}} {values[by_kind[kind]]}'
        for kind in kinds
        for state, values in (("due", due_counts), ("left", left))
    ]


def stamp(value: datetime) -> str:
    return repr(value.timestamp())


ABSENT = ["brain_purge_policy_set 0"]
NEVER = ["brain_purge_policy_set 1"]


async def test_without_a_record(db_url: str) -> None:
    assert purge_lines(await scrape(db_url, None)) == ABSENT
    assert purge_lines(await scrape(db_url, WINDOW_SECONDS)) == NEVER


async def test_the_samples_of_a_failed_and_of_a_good_run(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await four_due(world)
    async with busy_and_broken(world, monkeypatch):
        await world.purge()
    ((found),) = await recorded(world.url)
    assert purge_lines(await scrape(world.url, WINDOW_SECONDS)) == [
        *items([2, 1, 1], [2, 1, 0]),
        "brain_purge_last_run_failed_steps 2",
        f"brain_purge_last_run_timestamp_seconds {stamp(found['finished_at'])}",
        "brain_purge_policy_set 1",
    ]
    assert purge_lines(await scrape(world.url, None)) == ABSENT

    await world.clean()
    ((good),) = await recorded(world.url)
    assert purge_lines(await scrape(world.url, WINDOW_SECONDS)) == [
        *items([2, 1, 0], [0, 0, 0]),
        "brain_purge_last_run_failed_steps 0",
        f"brain_purge_last_run_timestamp_seconds {stamp(good['finished_at'])}",
        f"brain_purge_last_success_timestamp_seconds {stamp(good['last_success_at'])}",
        "brain_purge_policy_set 1",
    ]


async def test_others_get_the_usual_answers(db_url: str) -> None:
    harness = support.build(db_url, purge_retention_seconds=WINDOW_SECONDS)
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await support.operator(conn)
        await support.operator(conn, "not-listed")
    for token, status, body in (
        (None, 401, support.UNAUTHORIZED_BODY),
        (harness.token("user"), 403, support.FORBIDDEN_BODY),
        (harness.token(name="not-listed"), 403, support.FORBIDDEN_BODY),
    ):
        response = await harness.get(token)
        assert (response.status_code, response.content) == (status, body)


@pytest.mark.parametrize("position", [0, 1, 2, 3, 8])
async def test_a_value_of_another_type_is_refused(position: int) -> None:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    row: list[object] = [now, now, 0, 0, 0, 0, 0, 0, 0]
    row[position] = "1"

    class Cursor:
        async def fetchall(self) -> list[list[object]]:
            return [row]

    class Conn:
        async def execute(self, *_: object) -> Cursor:
            return Cursor()

    with pytest.raises(CatalogValueRefused):
        await purge_metrics.purge_samples(Conn(), True)  # type: ignore[arg-type]


# --- 7: only times and counts --------------------------------------------------------------------


async def test_only_times_and_counts(world: PurgeWorld) -> None:
    columns = await world.rows(
        "SELECT column_name, udt_name FROM information_schema.columns "
        "WHERE table_name = 'purge_record'"
    )
    assert dict(columns) == {
        "id": "bool",
        "started_at": "timestamptz",
        "finished_at": "timestamptz",
        "last_success_at": "timestamptz",
        "failed_steps": "int8",
        **dict.fromkeys(COUNTS, "int8"),
    }
    await due(world)  # canaries in every text field of the items and in a source's name
    await world.clean()
    ((row,),) = await world.rows("SELECT r::text FROM purge_record r")
    body = await scrape(world.url, WINDOW_SECONDS)
    # the control: the scrape shows the record and the source that stays
    assert "brain_purge_items" in body
    assert str(world.source()) in body
    purged = "\n".join(purge_lines(body))
    for text in (row, body):
        assert CANARY not in text
    for source in (world.source(), world.source(other=True)):
        assert str(source) not in row
        assert str(source) not in purged


# --- 8: what a scrape reads ----------------------------------------------------------------------


async def test_a_scrape_reads_the_record_and_no_item_table(db_url: str) -> None:
    seen: list[str] = []

    class Recording:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def execute(self, query: Any, *given: Any, **named: Any) -> Any:
            seen.append(query.decode() if isinstance(query, bytes) else str(query))
            return await self._inner.execute(query, *given, **named)

    harness = support.build(
        db_url,
        connections=support.CountingConnections(db_url, wrap=Recording),
        purge_retention_seconds=WINDOW_SECONDS,
    )
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await support.operator(conn)
    assert (await harness.get(harness.token())).status_code == 200
    assert any("FROM purge_record" in query for query in seen)
    for table in ("assets", "asset_revisions", "coverage_", "content_objects", "extractions"):
        assert not any(table in query for query in seen), table
