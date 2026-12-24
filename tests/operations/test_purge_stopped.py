"""A purge that is stopped, and what crashes of others leave (M12-6 criteria 8 and 15), on real
PostgreSQL, S3 and OpenSearch. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.core import s3_content_store
from brain.core.catalog import purge as catalog
from brain.core.http_embedder import HttpEmbedder
from brain.core.job_types import utc_now
from brain.core.s3_content_store import S3ContentStore
from brain.operations import purge, purge_run
from brain.relationships import store_purge
from brain.search import index_ledger, index_locks, index_purge, index_rebuild
from brain.search.index_writer import Writer
from brain.search.opensearch_client import OpenSearchClient
from tests.core.content_store_support import silent_database
from tests.operations.purge_support import PurgeWorld, purge_world
from tests.operations.test_purge import A_ONE, A_TWO, B_ONE, cut, filled

pytestmark = pytest.mark.anyio

Awaited = Callable[..., Awaitable[Any]]


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


class Stopped(BaseException):
    """The process ends here: no step of the run catches it."""


def stopping(real: Awaited, *, after: bool) -> Awaited:
    async def stopped(*given: Any, **named: Any) -> Any:
        if after:
            await real(*given, **named)
        raise Stopped

    return stopped


# --- 15: stopped ---------------------------------------------------------------------------------

STEPS: dict[str, tuple[Any, str]] = {
    "replaced": (index_purge, "purge_replaced"),
    "documents": (OpenSearchClient, "bulk"),
    "entries": (index_purge, "remove"),
    "relationships": (store_purge, "forget"),
    "items": (catalog, "purge_items"),
    "batch": (purge_run.Purge, "_batch"),
    "code": (purge_run.code_purge, "purge_code"),  # type: ignore[attr-defined]
    "mirrors": (purge_run.Purge, "_mirrors"),
    "records": (purge_run.extraction_purge, "purge_records"),  # type: ignore[attr-defined]
    "object": (s3_content_store, "_to_its_end"),
    "row": (S3ContentStore, "delete"),
}


@pytest.mark.parametrize("step", STEPS)
async def test_the_next_run_finishes_a_stopped_one(
    world: PurgeWorld, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "retired", A_ONE)
    await world.expire()
    monkeypatch.setattr(purge_run, "PURGE_BATCH", 1)
    owner, name = STEPS[step]
    with monkeypatch.context() as patched:
        patched.setattr(owner, name, stopping(getattr(owner, name), after=True))
        with pytest.raises(Stopped):
            await world.purge()
    await world.clean()
    assert await world.traces() == []
    for item in (A_ONE, A_TWO):
        assert await world.hold.deleted(item)
        assert await world.seen_by(item) == []
    assert await world.documents_of(B_ONE)
    after = await world.everything()
    assert not any((await world.clean()).totals.values())
    assert await world.everything() == after


async def test_an_orphan_document_of_a_due_item_is_swept(world: PurgeWorld) -> None:
    """A crash between the write of the documents and their entry; the sweep finds them only
    while the item is due."""
    await filled(world, canary=A_ONE)
    asset = await world.id_of(A_ONE)
    await world.rows("DELETE FROM search_index_entries WHERE asset_id = %s", asset)
    assert await world.documents_of(A_ONE)
    await cut(world, "deleted", A_ONE)
    await world.expire()
    await world.clean()
    assert await world.traces() == []


async def test_the_sweep_comes_before_the_first_batch(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the batches the orphan of a stopped run would be out of every later run's reach."""
    await filled(world, canary=A_ONE)
    await world.rows(
        "DELETE FROM search_index_entries WHERE asset_id = %s", await world.id_of(A_ONE)
    )
    await cut(world, "deleted", A_ONE)
    await world.expire()
    with monkeypatch.context() as patched:
        real = purge_run.Purge._batch
        patched.setattr(purge_run.Purge, "_batch", stopping(real, after=True))
        with pytest.raises(Stopped):
            await world.purge()
    await world.clean()
    assert await world.traces() == []


# --- 15: replaced and abandoned indexes ----------------------------------------------------------


async def killed_rebuild(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, *, switched: bool
) -> None:
    """A rebuild whose process ends right before its switch, or in its grace after it: an index
    with every document that the alias does not name."""

    async def dies(*_: object) -> None:
        raise Stopped

    client = OpenSearchClient(world.settings)
    embedder = HttpEmbedder(world.settings)
    try:
        with monkeypatch.context() as patched:
            if not switched:
                patched.setattr(OpenSearchClient, "switch_alias", dies)
            with pytest.raises(Stopped):
                await index_rebuild.rebuild(
                    world.env, embedder, client, lock_wait=5, grace=60, sleep=dies
                )
    finally:
        await embedder.aclose()
        await client.aclose()
    assert len(await world.indexes()) == 2


@pytest.mark.parametrize("switched", [False, True])
async def test_the_index_of_a_killed_rebuild_goes_with_one_run(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, switched: bool
) -> None:
    await filled(world, canary=A_ONE)
    await killed_rebuild(world, monkeypatch, switched=switched)
    assert {place.split("/")[0] for place in await world.traces()} >= set(await world.indexes())
    await cut(world, "deleted", A_ONE)
    await world.expire()
    assert (await world.clean()).totals["indexes"] == 1
    assert len(await world.indexes()) == 1
    assert await world.traces() == []
    assert await world.documents_of(B_ONE)


async def test_a_running_rebuild_loses_no_index(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await filled(world)
    await killed_rebuild(world, monkeypatch, switched=False)
    held = await world.indexes()
    async with await world.hold.connect() as conn, index_locks.rebuild_lock(conn):
        report = await world.purge()
    assert [(p.step, p.error, p.busy) for p in report.problems] == [
        ("indexes", "RebuildBusy", True)
    ]
    assert await world.indexes() == held


async def test_an_index_that_is_being_created_is_kept(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first index job, held between the index and its alias: the purge waits for it."""
    await world.hold.rig.sync()
    world.put(A_ONE, "# Heading\n\nText.\n")
    await world.hold.rig.sync()
    await world.work("extract")
    made, go = asyncio.Event(), asyncio.Event()
    real = OpenSearchClient.put_alias

    async def slow(self: OpenSearchClient, index: str, alias: str) -> None:
        made.set()
        await go.wait()
        await real(self, index, alias)

    monkeypatch.setattr(OpenSearchClient, "put_alias", slow)
    job = asyncio.create_task(world.work("index"))
    await asyncio.wait_for(made.wait(), 30)
    run = asyncio.create_task(world.purge())
    await world.hold.wait_for_blocked("pg_advisory_lock")
    go.set()
    await job
    report = await run
    assert report.problems == []
    assert report.totals["indexes"] == 0
    assert await world.documents_of(A_ONE)


async def test_without_an_alias_no_index_is_deleted(world: PurgeWorld) -> None:
    await filled(world, canary=A_ONE)
    (index,) = await world.indexes()
    await world.call("DELETE", f"/{index}/_alias/{world.fields['search_index']}")
    await cut(world, "deleted", A_ONE)
    await world.expire()
    before = (await world.everything())["tables"]
    report = await world.purge()
    assert [(p.step, p.error, p.busy) for p in report.problems] == [
        ("indexes", "IndexStale", False),
        ("items", "IndexStale", False),  # its entries lead to an index that nothing names
    ]
    assert await world.indexes() == [index]
    assert (await world.everything())["tables"] == before


async def test_without_an_index_the_catalog_part_goes_on(world: PurgeWorld) -> None:
    world.put_canary(A_ONE, collection="A")
    await world.hold.rig.sync()
    await world.work("extract", "link_relationships")
    await cut(world, "deleted", A_ONE)
    await world.expire()
    assert (await world.clean()).totals["deleted"] == 1
    assert await world.traces() == []


async def test_opensearch_down_leaves_the_catalog(world: PurgeWorld) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "deleted", A_ONE)
    await world.expire()
    before = (await world.everything())["tables"]
    url, world.fields["search_url"] = world.fields["search_url"], "http://127.0.0.1:9"
    report = await world.purge()
    world.fields["search_url"] = url
    assert [(p.step, p.error) for p in report.problems] == [
        ("indexes", "IndexUnavailable"),
        ("items", "IndexUnavailable"),
    ]
    assert (await world.everything())["tables"] == before


async def test_an_index_job_cannot_write_during_the_purge(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source lock is held from the sweep to the last batch: a job that read the item before
    it was purged writes no document and no entry after."""
    await filled(world, canary=A_ONE)
    asset = await world.id_of(A_ONE)
    await world.rows("UPDATE search_index_entries SET meta_digest = sha256('x') ")
    reached, go = asyncio.Event(), asyncio.Event()
    write = Writer.write

    async def slow(self: Writer, group: Any) -> None:
        reached.set()
        await go.wait()
        await write(self, group)

    monkeypatch.setattr(Writer, "write", slow)
    job = asyncio.create_task(world.work("index"))
    await asyncio.wait_for(reached.wait(), 30)
    await cut(world, "deleted", A_ONE)
    await world.expire()
    run = asyncio.create_task(world.purge())
    await world.hold.wait_for_blocked("pg_advisory_lock")
    go.set()
    await job
    assert (await run).problems == []
    async with world.env.connect() as conn:
        assert await index_ledger.chunk_counts(conn, world.source(), [asset]) == {}
    assert await world.traces() == []


# --- 8: the clocks -------------------------------------------------------------------------------


def shifted(by: timedelta) -> Callable[[], datetime]:
    return lambda: utc_now() + by


def fixed(at: datetime) -> Callable[[], datetime]:
    return lambda: at


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("days", [31, -31])
async def test_a_wrong_clock_purges_nothing(world: PurgeWorld, days: int, dry_run: bool) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "retired", A_ONE)
    await world.env.store.put(uuid4().bytes, "text/plain")
    await world.rows(
        "UPDATE collections SET retired_at = now() - interval '1 minute' "
        "WHERE retired_at IS NOT NULL"
    )
    before = await world.everything()
    with pytest.raises(purge.Refused) as refused:
        await world.purge(dry_run=dry_run, clock=shifted(timedelta(days=days)))
    assert str(refused.value) == "the clocks disagree"
    assert await world.everything() == before


async def test_the_bound_of_the_clock_difference() -> None:
    now = utc_now()

    class Fixed:
        def transaction(self) -> Any:
            return silent_database()

        async def execute(self, _: str) -> Any:
            return self

        async def fetchone(self) -> tuple[datetime]:
            return (now,)

    conn: Any = Fixed()
    for sign in (1, -1):
        found = await purge._moment(conn, 86_400, fixed(now + sign * timedelta(seconds=300)))
        assert found == purge_run.Moment(now, now - timedelta(days=1))
        for more in (timedelta(seconds=301), timedelta(seconds=300, microseconds=1)):
            with pytest.raises(purge.Refused):
                await purge._moment(conn, 86_400, fixed(now + sign * more))


async def test_the_window_is_measured_by_the_database(world: PurgeWorld) -> None:
    """The command's clock is 299 s ahead: an item inside the window by the database is kept."""
    await filled(world)
    await cut(world, "retired", A_ONE)
    await world.expire()
    await world.rows(
        "UPDATE collections SET retired_at = now() - interval '30 days' + interval '1 minute' "
        "WHERE retired_at IS NOT NULL"
    )
    report = await world.purge(clock=shifted(timedelta(seconds=299)))
    assert report.problems == []
    assert report.totals["retired"] == 0
    assert not await world.hold.deleted(A_ONE)


async def test_a_jump_of_the_database_clock_makes_nothing_more_due(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database's ``now()`` is 31 days ahead from right after the start of the run."""
    await filled(world)
    await cut(world, "retired", A_ONE)
    await world.env.store.put(b"put a minute ago", "text/plain")
    await world.rows("CREATE TABLE clock_jump (by interval)")
    await world.rows(
        "CREATE FUNCTION public.now() RETURNS timestamptz LANGUAGE sql STABLE AS "
        "$$ SELECT pg_catalog.now() + coalesce((SELECT by FROM public.clock_jump), '0') $$"
    )
    name = world.fields["database_name"]
    await world.rows(f'ALTER DATABASE "{name}" SET search_path TO public, pg_catalog')
    real = purge._moment

    async def jumps(*given: Any) -> purge_run.Moment:
        found = await real(*given)
        await world.rows("INSERT INTO clock_jump VALUES ('31 days')")
        return found

    objects = world.objects()
    with monkeypatch.context() as patched:
        patched.setattr(purge, "_moment", jumps)
        report = await world.clean()
    ((ahead,),) = await world.rows("SELECT now() > pg_catalog.now() + interval '30 days'")
    assert ahead
    assert not any(report.totals.values())
    assert world.objects() == objects
    # The control: a run that starts after the jump, with a clock that agrees, purges.
    later = await world.purge(clock=shifted(timedelta(days=31)))
    assert (later.totals["retired"], later.totals["blobs"] > 0) == (2, True)
