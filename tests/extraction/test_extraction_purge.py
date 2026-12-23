"""The purge of extraction records and of the results they leave (M12-6 decision 9; criteria 10, 11
and 13), with the real extract job. Synthetic data only.

A purged item is stood in for by a deleted asset row: its revisions go with it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.content_purge import blob_cutoff, purge_blobs
from brain.core.content_store import hash_bytes
from brain.extraction import extraction_purge
from brain.extraction.extraction_purge import purge_records
from brain.extraction.extraction_store import Pending, write_link
from brain.extraction.records import extraction_for, load_document
from tests.extraction.job_support import PLAIN, Adapter, World, document

pytestmark = pytest.mark.anyio

OLD = timedelta(days=2)


@contextlib.asynccontextmanager
async def autocommit(world: World) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    async with await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True) as conn:
        yield conn


async def age(world: World, by: timedelta = OLD) -> None:
    await world.execute("UPDATE content_objects SET stored_at = now() - %s", by)


async def cutoff(world: World) -> datetime:
    return blob_cutoff((await world.rows("SELECT now()"))[0][0])


async def purge(world: World) -> tuple[int, int]:
    """The two steps in the order a run takes them."""
    before = await cutoff(world)
    async with autocommit(world) as conn:
        records = await purge_records(conn, before)
        return records, await purge_blobs(conn, world.store, before)


async def remove(world: World, asset: UUID) -> None:
    await world.execute("DELETE FROM assets WHERE id = %s", asset)


async def readable(world: World, revision: UUID) -> bool:
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    return record is not None and await load_document(world.store, record) is not None


async def results(world: World) -> set[str]:
    return {row[0] for row in await world.rows("SELECT result_hash FROM extractions")}


async def ledger(world: World) -> set[str]:
    return {row[0] for row in await world.rows("SELECT content_hash FROM content_objects")}


async def test_shared_bytes_go_with_the_last_item(world: World) -> None:
    one, two = await world.source(), await world.source()
    first, _ = await world.add(one, "first", document("shared"))
    second, kept = await world.add(two, "second", document("shared"))
    await world.run(one, Adapter())
    await world.run(two, Adapter())
    await age(world)
    blobs, links = await ledger(world), await world.links()
    assert len(blobs) == 2  # the source blob and its one result

    await remove(world, first)
    assert await purge(world) == (0, 0)
    assert await ledger(world) == blobs
    assert (await world.links())[kept] == links[kept]
    assert await readable(world, kept)

    await remove(world, second)
    assert await purge(world) == (1, 2)
    assert await ledger(world) == set()
    for item in blobs:
        assert not await world.store.exists(item)
    assert await purge(world) == (0, 0)


async def test_two_source_blobs_with_one_result(world: World) -> None:
    source = await world.source()
    first, _ = await world.add(source, "first", document("one"))
    second, _ = await world.add(source, "second", document("two"))
    await world.run(source, Adapter())
    (shared, other) = sorted(await results(world))
    await world.execute("UPDATE extractions SET result_hash = %s", shared)
    await age(world)
    await remove(world, first)
    assert await purge(world) == (1, 2)  # its source blob, and the result nothing names now
    assert not await world.store.exists(other)
    assert await world.store.exists(shared)
    await remove(world, second)
    assert await purge(world) == (1, 2)
    assert await ledger(world) == set()


async def test_a_record_stays_while_its_source_blob_is_young(world: World) -> None:
    source = await world.source()
    asset, _ = await world.add(source, "item")
    await world.run(source, Adapter())
    await remove(world, asset)
    before = await cutoff(world)
    source_hash = hash_bytes(document("item"))
    move = "UPDATE content_objects SET stored_at = %s WHERE content_hash = %s"
    await world.execute(move, before + timedelta(seconds=1), source_hash)
    async with autocommit(world) as conn:
        assert await purge_records(conn, before) == 0
        await world.execute(move, before, source_hash)
        assert await purge_records(conn, before) == 1


async def test_a_record_whose_source_blob_has_no_row_goes(world: World) -> None:
    source = await world.source()
    asset, _ = await world.add(source, "item")
    await world.run(source, Adapter(fails="corrupt"))
    await remove(world, asset)
    await world.execute("DELETE FROM content_objects")
    assert await purge(world) == (1, 0)


async def test_a_result_without_a_record_is_collected_after_the_grace(world: World) -> None:
    """A crash of the extract job between its put and its insert, and an insert race it lost."""
    ref = await world.store.put(b"an encoded result", "application/x-synthetic")
    assert await purge(world) == (0, 0)
    assert await world.store.exists(ref.content_hash)
    await age(world)
    assert await purge(world) == (0, 1)
    assert not await world.store.exists(ref.content_hash)


@pytest.mark.parametrize("batch", [1, 2, 1000])
async def test_every_batch_is_done(
    world: World, monkeypatch: pytest.MonkeyPatch, batch: int
) -> None:
    monkeypatch.setattr(extraction_purge, "RECORD_BATCH", batch)
    source = await world.source()
    made = [await world.add(source, f"item-{n}") for n in range(5)]
    await world.run(source, Adapter())
    await age(world)
    for asset, _ in made[:4]:
        await remove(world, asset)
    assert await purge(world) == (4, 8)
    assert len(await results(world)) == 1


async def test_the_extract_job_between_the_steps_makes_no_purged_text_again(world: World) -> None:
    """M07-10's repair makes a lost result again while a revision names the record. Here the
    revision and then the record go first, so the job finds nothing to repair at any point."""
    source = await world.source()
    gone, _ = await world.add(source, "gone")
    _, kept = await world.add(source, "kept")
    adapter = Adapter()
    await world.run(source, adapter)
    await age(world)
    (gone_result,) = [
        row[0]
        for row in await world.rows(
            "SELECT result_hash FROM extractions WHERE content_hash = %s",
            hash_bytes(document("gone")),
        )
    ]
    calls = len(adapter.calls)
    await remove(world, gone)
    await world.run(source, adapter)
    before = await cutoff(world)
    async with autocommit(world) as conn:
        await purge_records(conn, before)
        await world.run(source, adapter)
        await purge_blobs(conn, world.store, before)
        await world.run(source, adapter)
    assert len(adapter.calls) == calls
    for content_hash in (gone_result, hash_bytes(document("gone"))):
        assert not await world.store.exists(content_hash)
    # The live item's result was kept; when it is lost, the job still makes it again.
    (kept_result,) = await results(world)
    assert await world.store.exists(kept_result)
    await world.store.delete(kept_result)
    await world.run(source, adapter)
    assert await world.store.exists(kept_result)
    assert await readable(world, kept)


async def test_a_job_that_is_running_when_its_item_goes_leaves_a_result_the_next_run_takes(
    world: World,
) -> None:
    source = await world.source()
    asset, _ = await world.add(source, "item")
    await age(world)
    adapter = Adapter()

    async def purge_during_the_extraction() -> None:
        await remove(world, asset)
        assert await purge(world) == (0, 1)

    adapter.hook = purge_during_the_extraction
    await world.run(source, adapter)
    (result,) = await results(world)
    assert await world.store.exists(result)
    # The source blob has no row now: the record goes at once, its result after the grace.
    assert await purge(world) == (1, 0)
    await age(world)
    assert await purge(world) == (0, 1)
    assert not await world.store.exists(result)


async def test_a_record_that_a_returning_item_links_is_kept(world: World) -> None:
    """The item returns with the same bytes while the purge waits for the store's put: either the
    link holds the record, and the purge skips it, or the locks show the revision."""
    source = await world.source()
    asset, _ = await world.add(source, "item")
    await world.run(source, Adapter())
    await age(world)
    await remove(world, asset)
    before = await cutoff(world)
    (record,) = [row[0] for row in await world.rows("SELECT id FROM extractions")]
    asset, revision = await world.add(source, "item")
    await age(world)  # only the revision keeps the record now
    pending = Pending(revision, asset, hash_bytes(document("item")), PLAIN, None)
    async with world.connect() as linking, autocommit(world) as conn, asyncio.timeout(30):
        async with linking.transaction():
            await write_link(
                linking, pending, selection="s", outcome="extracted", extraction_id=record
            )
            assert await purge_records(conn, before) == 0
        assert await purge_records(conn, before) == 0
    assert len(await results(world)) == 1


async def test_a_record_that_gains_a_revision_after_it_was_picked_is_kept(world: World) -> None:
    """The records are checked again, in a new statement, once they are locked."""
    source = await world.source()
    asset, _ = await world.add(source, "item")
    await world.run(source, Adapter())
    await age(world)
    await remove(world, asset)
    before = await cutoff(world)
    async with autocommit(world) as conn:

        class Late:
            """Adds the revision between the pick and the delete."""

            info = conn.info
            transaction = conn.transaction
            statements = 0

            async def execute(self, *args: Any) -> Any:
                self.statements += 1
                if self.statements == 2:
                    await world.add(source, "item")
                    await age(world)
                return await conn.execute(*args)

        late: Any = Late()
        assert await purge_records(late, before) == 0
        assert late.statements == 2
    assert len(await results(world)) == 1


async def test_a_connection_in_a_transaction_is_refused(world: World) -> None:
    before = await cutoff(world)
    async with autocommit(world) as conn, conn.transaction():
        with pytest.raises(ValueError, match="outside a transaction"):
            await purge_records(conn, before)
