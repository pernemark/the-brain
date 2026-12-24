"""The bucket check beside a put, a purge and a store or ledger that changes under it (M12-32
criteria 5 and 8). Every race is forced through a hook of the store, never by timing.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from brain.core import content_check
from brain.core.content_check import LimitReached
from brain.core.content_purge import blob_cutoff, purge_blobs
from brain.core.content_store import BlobRef, ContentStoreUnavailable, object_key
from brain.core.s3_content_store import S3ContentStore
from tests.core.conftest import S3Env
from tests.core.content_check_support import Bench, bench_on
from tests.core.content_store_support import provider

pytestmark = pytest.mark.anyio


@pytest.fixture
async def bench(s3_env: S3Env) -> AsyncIterator[Bench]:
    async with bench_on(s3_env) as made:
        yield made


def two() -> list[tuple[str, bytes]]:
    made = [secrets.token_bytes(32), secrets.token_bytes(32)]
    return sorted((hashlib.sha256(data).hexdigest(), data) for data in made)


async def media_types(bench: Bench, content_hash: str) -> list[str]:
    found = await bench.execute(
        "SELECT media_type FROM content_objects WHERE content_hash = %s", content_hash
    )
    return [row[0] for row in found]


async def test_a_put_before_the_insert_keeps_its_own_row(bench: Bench) -> None:
    await bench.blobs(3)
    (first, first_data), (second, second_data) = two()
    bench.object_only(first_data)
    bench.object_only(second_data)
    store = bench.hooked()
    writer = S3ContentStore(bench.settings, provider(bench.url))

    async def put_the_second(content_hash: str) -> None:
        if content_hash == first:  # the ledger page has been read: no row for the second
            await writer.put(second_data, "text/markdown")

    store.on_exists = put_the_second
    report = await bench.check(store)
    assert report.counts.adopted == 1
    assert await media_types(bench, second) == ["text/markdown"]
    await bench.agree()


async def test_a_put_after_the_insert_waits_and_keeps_the_object(bench: Bench) -> None:
    await bench.blobs(3)
    data = secrets.token_bytes(32)
    content_hash = bench.object_only(data)
    store = bench.hooked()
    writer = S3ContentStore(bench.settings, provider(bench.url))
    puts: list[asyncio.Task[BlobRef]] = []

    async def put_meanwhile(_: str) -> None:
        puts.append(asyncio.create_task(writer.put(data, "text/markdown")))
        await bench.waits_for_a_lock()

    store.on_exists = put_meanwhile
    assert (await bench.check(store)).counts.adopted == 1
    await puts[0]
    assert await writer.get(content_hash) == data
    await bench.agree()


async def test_a_put_waits_while_the_row_of_a_lost_object_is_held(bench: Bench) -> None:
    await bench.blobs(3)
    data = secrets.token_bytes(32)
    content_hash = hashlib.sha256(data).hexdigest()
    await bench.row(content_hash)
    store = bench.hooked()
    writer = S3ContentStore(bench.settings, provider(bench.url))
    puts: list[asyncio.Task[BlobRef]] = []

    async def put_meanwhile(_: str) -> None:
        puts.append(asyncio.create_task(writer.put(data, "text/markdown")))
        await bench.waits_for_a_lock()

    store.on_exists = put_meanwhile
    assert (await bench.check(store)).counts.lost_unused == 1
    await puts[0]
    assert await media_types(bench, content_hash) == ["text/markdown"]
    assert await writer.get(content_hash) == data
    await bench.agree()


async def test_a_row_that_a_put_made_young_is_kept(bench: Bench) -> None:
    """The put's first step, after the ledger page has been read: the lock checks the age."""
    await bench.blobs(3)
    first, second = sorted(await bench.rows_only(2))
    store = bench.hooked()

    async def touch_the_second(content_hash: str) -> None:
        if content_hash == first:
            await bench.execute(
                "UPDATE content_objects SET stored_at = now() WHERE content_hash = %s", second
            )

    store.on_exists = touch_the_second
    assert (await bench.check(store)).counts.lost_unused == 1
    assert await bench.hashes() & {first, second} == {second}


async def test_an_object_that_is_there_after_all_keeps_its_row(bench: Bench) -> None:
    """The listing only chooses: the store is asked about the hash itself."""
    await bench.blobs(3)
    data = secrets.token_bytes(32)
    content_hash = hashlib.sha256(data).hexdigest()
    await bench.row(content_hash)
    store = bench.hooked()

    async def appears(_: str) -> None:
        bench.put_key(object_key(content_hash), data)

    store.on_exists = appears
    assert (await bench.check(store)).counts.lost_unused == 0
    await bench.agree()


async def test_a_purge_that_deletes_between_the_listing_and_the_insert(bench: Bench) -> None:
    kept = await bench.blobs(3)
    for content_hash in kept:
        await bench.revision_of(content_hash)
    [purged] = await bench.blobs(1)
    store = bench.hooked()
    deleted: list[int] = []

    async def purge() -> None:
        async with await psycopg.AsyncConnection.connect(bench.url, autocommit=True) as conn:
            row = await (await conn.execute("SELECT now()")).fetchone()
            assert row is not None
            deleted.append(await purge_blobs(conn, bench.hooked(), blob_cutoff(row[0])))

    store.after_second_listing = purge
    report = await bench.check(store)
    assert (deleted, report.counts.adopted, report.counts.lost_unused) == ([1], 0, 0)
    assert purged not in await bench.hashes()
    await bench.agree()


async def test_a_listing_that_breaks_off_writes_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(content_check, "CHECK_PAGE", 5)
    await bench.blobs(12)
    bench.objects_only(2)
    await bench.rows_only(2)
    before = await bench.snapshot()
    store = bench.hooked()

    async def break_off(page: int) -> None:
        if page == 2:
            raise ContentStoreUnavailable

    store.on_page = break_off
    with pytest.raises(ContentStoreUnavailable):
        await bench.check(store)
    assert store.pages == 2
    assert await bench.snapshot() == before


@pytest.mark.parametrize("candidate", ["unknown", "lost"])
async def test_a_store_that_cannot_answer_is_not_a_no(bench: Bench, candidate: str) -> None:
    await bench.blobs(3)
    if candidate == "unknown":
        bench.objects_only(1)
    else:
        await bench.rows_only(1)
    before = await bench.snapshot()
    store = bench.hooked()

    async def cannot(_: str) -> None:
        raise ContentStoreUnavailable

    store.on_exists = cannot
    with pytest.raises(ContentStoreUnavailable):
        await bench.check(store)
    assert await bench.snapshot() == before


@pytest.mark.parametrize(
    ("known", "flags", "gone"),
    [
        (30, {}, 10),
        (150, {}, 15),
        (30, {"allow_unknown": True}, 10),
        (30, {"allow_missing": True}, 30),
    ],
)
async def test_a_bucket_emptied_between_the_passes(
    bench: Bench, known: int, flags: dict[str, Any], gone: int
) -> None:
    await bench.blobs(known)
    store = bench.hooked()

    async def emptied() -> None:
        bench.empty_bucket()

    store.before_second_pass = emptied
    if gone < known:
        with pytest.raises(LimitReached):
            await bench.check(store, **flags)
    else:
        assert (await bench.check(store, **flags)).counts.lost_unused == gone
    assert len(await bench.rows()) == known - gone


@pytest.mark.parametrize(
    ("flags", "adopted"),
    [({}, 10), ({"allow_missing": True}, 10), ({"allow_unknown": True}, 30)],
)
async def test_a_ledger_emptied_between_the_passes(
    bench: Bench, flags: dict[str, Any], adopted: int
) -> None:
    await bench.blobs(30)
    store = bench.hooked()

    async def emptied() -> None:
        await bench.execute("DELETE FROM content_objects")

    store.before_second_pass = emptied
    if adopted < 30:
        with pytest.raises(LimitReached):
            await bench.check(store, **flags)
    else:
        assert (await bench.check(store, **flags)).counts.adopted == adopted
    assert len(await bench.rows()) == adopted


async def test_young_rows_are_not_in_the_limit_of_the_second_pass(bench: Bench) -> None:
    """150 old rows allow 15 deletions; counted with the 100 young ones they would allow 25."""
    await bench.blobs(150)
    await bench.rows_only(100, timedelta(hours=1))
    store = bench.hooked()

    async def empty_the_bucket() -> None:
        bench.empty_bucket()

    store.before_second_pass = empty_the_bucket
    with pytest.raises(LimitReached):
        await bench.check(store)
    assert len(await bench.rows()) == 250 - 15
