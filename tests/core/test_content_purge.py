"""The purge of blobs nothing refers to (M12-29, criteria 1, 3 and 5), on the fake and on the
real store, with a real ledger. Synthetic content only.

Each test has a ledger of its own, since the purge reads all of it.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from brain.core import content_purge
from brain.core.content_purge import BLOB_GRACE, blob_cutoff, purge_blobs
from brain.core.content_store import ContentStore, ContentStoreUnavailable
from brain.core.s3_content_store import S3ContentStore
from brain.testing.fake_content_store import FakeContentStore
from tests.core.conftest import S3Env
from tests.core.content_purge_support import (
    WAIT_SECONDS,
    SteppedConnection,
    Stop,
    stepped_provider,
    stepped_store,
)
from tests.core.content_store_support import Backdoor, ledger_rows, provider, set_age

pytestmark = pytest.mark.anyio

OLD = timedelta(days=2)


class World:
    """A store with its ledger, and the age of each blob in the test's hands."""

    def __init__(self, store: ContentStore, backdoor: Backdoor, url: str, settings: Any) -> None:
        self.store = store
        self.backdoor = backdoor
        self.url = url
        self.settings = settings

    async def blob(self, age: timedelta = OLD) -> tuple[bytes, str]:
        data = secrets.token_bytes(48)
        ref = await self.store.put(data, "text/plain")
        await set_age(self.url, ref.content_hash, age)
        return data, ref.content_hash

    async def held(self, content_hash: str) -> tuple[int, int]:
        """How many objects and how many ledger rows the blob has."""
        rows = await ledger_rows(self.url, content_hash)
        return len(self.backdoor.keys(content_hash)), len(rows)

    async def execute(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        async with provider(self.url)() as conn:
            cursor = await conn.execute(sql.encode(), params)
            return await cursor.fetchall() if cursor.description else []

    async def cutoff(self) -> datetime:
        return blob_cutoff((await self.execute("SELECT now()"))[0][0])

    async def purge(self, store: ContentStore | None = None) -> int:
        async with provider(self.url)() as conn:
            return await purge_blobs(conn, store or self.store, await self.cutoff())

    async def revision_of(self, content_hash: str) -> None:
        """A source, an item and its fetched revision that names the blob."""
        await self.execute(
            "WITH s AS (INSERT INTO sources (name, connector_type) VALUES (%s, 'fake') "
            "RETURNING id), a AS (INSERT INTO assets (source_id, external_id, path) "
            "SELECT id, 'x', 'x' FROM s RETURNING id) "
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
            "SELECT id, '1', %s, 'fetched' FROM a",
            f"s-{secrets.token_hex(8)}",
            content_hash,
        )

    async def record_of(self, source_hash: str, result_hash: str) -> None:
        await self.execute(
            "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, "
            "status, result_hash) VALUES (%s, 'text/plain', 'fake', '1', 'extracted', %s)",
            source_hash,
            result_hash,
        )


@pytest.fixture(params=["fake", "s3"])
async def world(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[World]:
    connect = provider(engine_url)
    if request.param == "fake":
        fake = FakeContentStore(connect)
        yield World(fake, fake, engine_url, None)
        return
    env: S3Env = request.getfixturevalue("s3_env")
    store = S3ContentStore(env.settings, connect)
    yield World(store, env.backdoor, engine_url, env.settings)


async def test_a_blob_nothing_refers_to_goes_with_its_row(world: World) -> None:
    _, content_hash = await world.blob()
    assert await world.purge() == 1
    assert await world.held(content_hash) == (0, 0)
    assert await world.purge() == 0


async def test_a_blob_inside_the_grace_is_kept(world: World) -> None:
    """To the second, by the database's clock: at the cutoff it goes, just after it it stays."""
    _, inside = await world.blob()
    _, at_the_bound = await world.blob()
    cutoff = await world.cutoff()
    for content_hash, put_at in ((inside, cutoff + timedelta(seconds=1)), (at_the_bound, cutoff)):
        await world.execute(
            "UPDATE content_objects SET stored_at = %s WHERE content_hash = %s",
            put_at,
            content_hash,
        )
    async with provider(world.url)() as conn:
        assert await purge_blobs(conn, world.store, cutoff) == 1
    assert await world.held(inside) == (1, 1)
    assert await world.held(at_the_bound) == (0, 0)


async def test_a_blob_is_kept_for_as_long_as_one_revision_names_it(world: World) -> None:
    _, content_hash = await world.blob()
    await world.revision_of(content_hash)
    await world.revision_of(content_hash)
    assert await world.purge() == 0
    first, second = [
        row[0] for row in await world.execute("SELECT id FROM asset_revisions ORDER BY id")
    ]
    await world.execute("DELETE FROM asset_revisions WHERE id = %s", first)
    assert await world.purge() == 0
    assert await world.held(content_hash) == (1, 1)
    await world.execute("DELETE FROM asset_revisions WHERE id = %s", second)
    assert await world.purge() == 1
    assert await world.held(content_hash) == (0, 0)


async def test_a_record_refers_to_its_result_and_not_to_its_source_blob(world: World) -> None:
    _, source = await world.blob()
    _, result = await world.blob()
    await world.record_of(source, result)
    assert await world.purge() == 1
    assert await world.held(source) == (0, 0)
    assert await world.held(result) == (1, 1)


async def test_a_result_of_two_records_goes_with_the_last(world: World) -> None:
    _, result = await world.blob()
    await world.record_of("a" * 64, result)
    await world.record_of("b" * 64, result)
    await world.execute("DELETE FROM extractions WHERE content_hash = %s", "a" * 64)
    assert await world.purge() == 0
    assert await world.held(result) == (1, 1)
    await world.execute("DELETE FROM extractions")
    assert await world.purge() == 1


async def test_a_row_whose_object_is_gone_is_collected(world: World) -> None:
    """What a purge leaves that stopped after the object request."""
    _, content_hash = await world.blob()
    async with provider(world.url)() as conn, conn.transaction():
        await world.store.delete(content_hash, conn)
        raise psycopg.Rollback
    assert await world.held(content_hash) == (0, 1)
    assert await world.purge() == 1
    assert await world.held(content_hash) == (0, 0)


async def test_the_blob_of_a_rolled_back_batch_is_collected_after_the_grace(world: World) -> None:
    """The put is not part of the transaction that records the revision."""
    data = secrets.token_bytes(48)
    ref = await world.store.put(data, "text/plain")
    async with provider(world.url)() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO sources (name, connector_type) VALUES ('batch', 'fake')",
        )
        await conn.execute(
            "INSERT INTO assets (source_id, external_id, path) SELECT id, 'x', 'x' FROM sources"
        )
        await conn.execute(
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
            "SELECT id, '1', %s, 'fetched' FROM assets",
            (ref.content_hash,),
        )
        raise psycopg.Rollback
    assert await world.purge() == 0
    assert await world.held(ref.content_hash) == (1, 1)
    await set_age(world.url, ref.content_hash, OLD)
    assert await world.purge() == 1
    assert await world.held(ref.content_hash) == (0, 0)


async def test_every_page_is_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(content_purge, "BLOB_PAGE", 2)
    blobs = [(await world.blob())[1] for _ in range(5)]
    await world.revision_of(sorted(blobs)[1])
    assert await world.purge() == 4
    left = await world.execute("SELECT content_hash FROM content_objects")
    assert left == [(sorted(blobs)[1],)]


async def test_a_blob_that_changed_after_the_page_was_read_is_kept(world: World) -> None:
    """The age and the references are checked again under the lock, not taken from the page."""
    blobs = sorted([(await world.blob())[1] for _ in range(3)])
    stop = Stop(3)  # before the first blob's lock: the page is read and holds all three
    cutoff = await world.cutoff()
    async with asyncio.timeout(WAIT_SECONDS), provider(world.url)() as conn:
        stepped: Any = SteppedConnection(conn, stop)
        purging = asyncio.create_task(purge_blobs(stepped, world.store, cutoff))
        await stop.wait()
        await set_age(world.url, blobs[0], timedelta(0))
        await world.revision_of(blobs[1])
        stop.release()
        assert await purging == 1
    assert [await world.held(item) for item in blobs] == [(1, 1), (1, 1), (0, 0)]


async def test_a_reference_committed_while_the_purge_waits_for_the_lock_is_seen(
    world: World,
) -> None:
    _, content_hash = await world.blob()
    async with asyncio.timeout(WAIT_SECONDS), provider(world.url)() as holder:
        async with holder.transaction():
            await holder.execute(
                "SELECT 1 FROM content_objects WHERE content_hash = %s FOR UPDATE", (content_hash,)
            )
            purging = asyncio.create_task(world.purge())
            while not (
                await world.execute("SELECT 1 FROM pg_locks WHERE NOT granted")
            ):  # the purge waits
                await asyncio.sleep(0.02)
            await world.revision_of(content_hash)
        assert await purging == 0
    assert await world.held(content_hash) == (1, 1)


async def test_a_failure_of_the_store_keeps_the_row_and_what_was_done(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    blobs = sorted([(await world.blob())[1] for _ in range(3)])
    real = world.store.delete

    async def fails_once(content_hash: str, conn: Any = None) -> None:
        if content_hash == blobs[1]:
            raise ContentStoreUnavailable
        await real(content_hash, conn)

    monkeypatch.setattr(world.store, "delete", fails_once)
    with pytest.raises(ContentStoreUnavailable):
        await world.purge()
    assert [await world.held(item) for item in blobs] == [(0, 0), (1, 1), (1, 1)]
    monkeypatch.undo()
    assert await world.purge() == 2


async def test_a_connection_in_a_transaction_is_refused(world: World) -> None:
    _, content_hash = await world.blob()
    async with provider(world.url)() as conn, conn.transaction():
        with pytest.raises(ValueError, match="outside a transaction"):
            await purge_blobs(conn, world.store, datetime.now(UTC))
    assert await world.held(content_hash) == (1, 1)


# --- A put and the purge at once (criterion 3) ---------------------------------------------------

# A put: 0 before the first statement, 1 before its commit, 2 after it, 3 and 4 around the object
# request, 5 before the second statement, 6 before its commit, 7 after it.
PUT_STEPS = 8
# The purge: 0 before the page, 1 before its commit, 2 after it, 3 before the lock, 4 before the
# reference check, 5 and 6 around the object request, 7 before the row, 8 before the commit, 9
# after it.
PURGE_STEPS = 10


@pytest.fixture(params=[False, True], ids=["whole", "object-gone"])
async def raced(request: pytest.FixtureRequest, world: World) -> tuple[bytes, str]:
    """An old blob nothing refers to; once as it was put, once without its object."""
    data, content_hash = await world.blob()
    if request.param:
        async with provider(world.url)() as conn, conn.transaction():
            await world.store.delete(content_hash, conn)
            raise psycopg.Rollback
    return data, content_hash


async def _race(stopped: asyncio.Task[Any], stop: Stop, other: Any) -> None:
    """Hold ``stopped`` at its step, run ``other`` until it ends or waits, then let both end."""
    await stop.wait()
    running = asyncio.create_task(other)
    await asyncio.wait({running}, timeout=0.4)
    stop.release()
    await asyncio.gather(stopped, running)
    assert stop.steps > stop.at


async def _whole(world: World, data: bytes, content_hash: str) -> None:
    assert await world.held(content_hash) == (1, 1)
    assert await world.store.get(content_hash) == data


@pytest.mark.parametrize("at", range(PUT_STEPS))
async def test_a_purge_during_a_put_leaves_the_blob(
    world: World, raced: tuple[bytes, str], at: int
) -> None:
    data, content_hash = raced
    stop = Stop(at)
    store = stepped_store(world.store, world.settings, stepped_provider(world.url, stop), stop)
    async with asyncio.timeout(WAIT_SECONDS):
        putting = asyncio.create_task(store.put(data, "text/plain"))
        await _race(putting, stop, world.purge())
    assert stop.steps == PUT_STEPS
    await _whole(world, data, content_hash)


@pytest.mark.parametrize("at", range(PURGE_STEPS))
async def test_a_put_during_a_purge_leaves_the_blob(
    world: World, raced: tuple[bytes, str], at: int
) -> None:
    data, content_hash = raced
    stop = Stop(at)
    store = stepped_store(world.store, world.settings, provider(world.url), stop)
    cutoff = await world.cutoff()
    async with asyncio.timeout(WAIT_SECONDS), provider(world.url)() as conn:
        stepped: Any = SteppedConnection(conn, stop)
        purging = asyncio.create_task(purge_blobs(stepped, store, cutoff))
        await _race(purging, stop, world.store.put(data, "text/plain"))
    await _whole(world, data, content_hash)


async def test_the_last_step_of_a_put_moves_stored_at_again(world: World) -> None:
    """The object request took as long as the grace: the time before it no longer protects."""
    data, content_hash = await world.blob()
    stop = Stop(4)  # after the object
    store = stepped_store(world.store, world.settings, stepped_provider(world.url, stop), stop)
    async with asyncio.timeout(WAIT_SECONDS):
        putting = asyncio.create_task(store.put(data, "text/plain"))
        await stop.wait()
        await set_age(world.url, content_hash, OLD)
        stop.release()
        await putting
    assert await world.purge() == 0
    await _whole(world, data, content_hash)


async def test_a_cancelled_purge_ends_its_transaction_after_the_object_request(
    s3_env: S3Env, engine_url: str
) -> None:
    """The real store, with an answer that is late: the row stays locked until the request ended,
    so no put can write the object before the request lands."""
    base = S3ContentStore(s3_env.settings, provider(engine_url))
    world = World(base, s3_env.backdoor, engine_url, s3_env.settings)
    data, content_hash = await world.blob()
    stop = Stop(5)  # in the thread, before the request is sent
    store = stepped_store(base, s3_env.settings, provider(engine_url), stop)
    cutoff = await world.cutoff()
    probe = "SELECT 1 FROM content_objects WHERE content_hash = %s FOR UPDATE NOWAIT"
    async with asyncio.timeout(WAIT_SECONDS), provider(engine_url)() as conn:
        stepped: Any = SteppedConnection(conn, stop)
        purging = asyncio.create_task(purge_blobs(stepped, store, cutoff))
        await stop.wait()
        for _ in range(3):  # a second cancellation does not end the wait either
            purging.cancel()
            await asyncio.sleep(0.05)
        assert not purging.done()
        with pytest.raises(psycopg.errors.LockNotAvailable):
            await world.execute(probe, content_hash)
        putting = asyncio.create_task(base.put(data, "text/plain"))
        await asyncio.wait({putting}, timeout=0.2)
        assert not putting.done()
        stop.release()
        with pytest.raises(asyncio.CancelledError):
            await purging
        await putting
    await _whole(world, data, content_hash)


def test_the_grace_is_a_day() -> None:
    assert timedelta(hours=24) == BLOB_GRACE
    now = datetime(2026, 12, 23, tzinfo=UTC)
    assert blob_cutoff(now) == datetime(2026, 12, 22, tzinfo=UTC)
