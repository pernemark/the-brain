"""An index job of a source goes on while a batch of its sync is open (``docs/work/M12-91.md``
criteria 4 and 5), and what it writes meanwhile does no harm. Real PostgreSQL and OpenSearch;
synthetic data only.

Nothing is decided by time: the batch stays open until the index job has ended, or something is
seen waiting for a lock.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import engine, jobs
from brain.core.catalog.assets import Change, apply_change
from brain.core.catalog.revisions import RevisionInput
from brain.core.job_registry import JobHandler
from brain.permissions.hit_verification import Hit, verify_hits
from brain.search import index_job, index_ledger
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.catalog.item_lock_support import FIRST, HANG, Item, begun, deletion, hiding, waits
from tests.core.engine_support import Pause, make_rig
from tests.permissions.support import FRESHNESS, scope, user
from tests.search.support import ALICE, PLAIN, World, bodies, lines

pytestmark = pytest.mark.anyio

BATCH = "SELECT DISTINCT pid FROM pg_locks WHERE relation = 'sync_checkpoints'::regclass"
"""The session whose batch is open: it holds its source's checkpoint row."""
WAITING = "SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))"


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


@pytest.fixture
async def world(url: str) -> AsyncIterator[World]:
    """A catalog and an index alias of this test alone."""
    made = World(url)
    yield made
    await made.drop_indexes()


# --- criterion 4: what came in between ------------------------------------------------------------


async def found(world: World, item: Item) -> bool:
    """Whether a reader who may see the item gets a hit that the index made of its old state."""
    alice = user("alice", ALICE)
    allowed = scope(item.source_id, principals=alice)
    hits = [Hit(item.asset_id, item.revision_id, "old text")]
    async with world.connect() as conn:
        kept = await verify_hits(conn, alice, allowed, hits, freshness=FRESHNESS)
    return bool(kept.hits)


async def due(world: World, item: Item) -> tuple[bool, bool]:
    """Whether the next index job takes the item's documents away, and whether it writes them."""
    entry = (await world.entries())[item.asset_id]
    async with world.connect() as conn:
        leaving = await index_ledger.leaving_page(conn, item.source_id, None, 10)
        pending = await index_ledger.pending_page(
            conn,
            item.source_id,
            None,
            index=entry["index_name"],
            layout=entry["terms_layout"],
            limit=10,
        )
    return bool(leaving), bool(pending)


@pytest.mark.parametrize("kind", ["deletion", "new revision", "hiding"])
async def test_an_entry_of_the_old_state_is_written_again(
    world: World, url: str, kind: str
) -> None:
    """The index job reads and writes the item as it is stored while a batch that changes it is
    open. After the commit no reader gets it, and the next job brings the documents into step."""
    source = await world.source()
    asset = await world.add(source, "a", lines("old text"))
    ((revision,),) = await world.rows("SELECT current_revision_id FROM assets")
    item = Item(source, "a", asset, revision)
    ref = await world.store.put(b"new", PLAIN)
    async with (
        await psycopg.AsyncConnection.connect(url, autocommit=True) as batch,
        await psycopg.AsyncConnection.connect(url, autocommit=True) as observer,
    ):
        await batch.execute("BEGIN")
        if kind == "new revision":
            new = RevisionInput("new", content_hash=ref.content_hash, media_type=PLAIN)
            await apply_change(batch, Change(source, "a", "changed", "k", path="a", revision=new))
        else:
            await {"deletion": deletion, "hiding": hiding}[kind](batch, item, FIRST)
        async with begun(world.run(source)) as job:
            assert not await waits(observer, job, batch), "the index job waits for the batch"
            await job
        assert (await world.entries())[asset]["revision_id"] == revision
        (document,) = await world.of(asset)
        assert (document["body"], len(document["perm_terms"])) == ("old text", 1)
        assert await found(world, item)  # nothing is committed: it is as it was
        await batch.execute("COMMIT")
    assert not await found(world, item)
    assert await due(world, item) == (kind == "deletion", kind != "deletion")
    if kind == "new revision":
        ((current,),) = await world.rows("SELECT current_revision_id FROM assets")
        assert current != revision
        await world.link(asset, current, lines("new text"), "extracted")
    await world.run(source)
    documents = await world.of(asset)
    if kind == "hiding":  # the documents stay, and nobody's terms are on them
        assert [document["perm_terms"] for document in documents] == [[]]
    else:
        assert bodies(documents) == (["new text"] if kind == "new revision" else [])
    assert not await found(world, item)


# --- criterion 5: the real jobs -------------------------------------------------------------------


async def test_the_index_job_ends_while_the_source_of_a_sync_answers_slowly(
    world: World, url: str
) -> None:
    """One worker, a sync that has written the first of two items and waits for the second, and an
    index job of the same source, which writes the entries of both."""
    async with (
        make_rig(url, worker_concurrency=2) as rig,
        await psycopg.AsyncConnection.connect(url, autocommit=True) as conn,
    ):
        for name in ("a", "b"):
            rig.add(name)
        await rig.sync()
        for name in ("a", "b"):
            asset, _, _, revision, _ = await rig.asset(name)
            await world.link(asset, revision, lines(f"text of {name}"), "extracted")
        client = OpenSearchClient(world.settings)
        index = JobHandler("index", index_job.build_handler(world.env, None, client), None)
        for name in ("a", "b"):
            rig.backend.change(name, b"two")
        slow = Pause()

        async def answers(external_id: str) -> None:
            if external_id == "b":
                await slow()

        rig.connector.hooks["fetch"] = answers

        async def add(kind: str) -> UUID:
            payload = {"source_id": str(rig.source_id), "run_id": str(uuid4())}
            return await jobs.enqueue(conn, kind, payload, str(uuid4()), clock=rig.clock)

        async def job(job_id: UUID) -> jobs.Job:
            now = await jobs.get(conn, job_id)
            assert now is not None
            return now

        stop = asyncio.Event()
        work = engine.run_worker(rig.env, stop, extra=[index], poll_seconds=0.01)
        try:
            async with begun(work) as worker, asyncio.timeout(HANG):
                sync = await add("sync")
                await slow.reached.wait()
                batch = await rig.one(BATCH)
                written = await add("index")
                while (ended := await job(written)).state in ("queued", "running"):
                    assert await rig.one(WAITING, batch) == 0, "the index job waits"
                    await asyncio.sleep(0.01)
                assert (ended.state, ended.attempts) == ("succeeded", 1)
                assert (await job(sync)).state == "running"
                assert len(await world.entries()) == 2
                slow.release()
                while (ended := await job(sync)).state == "running":
                    await asyncio.sleep(0.01)
                assert (ended.state, ended.attempts) == ("succeeded", 1)
                stop.set()
                await worker
        finally:
            await client.aclose()
        for name in ("a", "b"):
            assert len(await rig.revisions(name)) == 2
            assert await rig.sees(name)
