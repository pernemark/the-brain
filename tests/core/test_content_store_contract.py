"""One contract for every ``ContentStore`` (spec D7): the fake and the S3 adapter run it.

The S3 variant needs ``BRAIN_TEST_S3_*`` and the ledger needs ``BRAIN_TEST_DATABASE_URL``: without
them the tests skip locally and fail in CI. Every test stores bytes of its own (random), so rows and
objects of different tests never meet.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator
from datetime import timedelta

import psycopg
import pytest

from brain.core.content_store import (
    BlobNotFound,
    BlobRef,
    ContentIntegrityError,
    ContentStore,
)
from brain.core.s3_content_store import S3ContentStore
from brain.testing.fake_content_store import FakeContentStore
from tests.core.conftest import S3Env
from tests.core.content_store_support import Backdoor, ledger_rows, provider, set_age

pytestmark = pytest.mark.anyio

BAD_HASHES = [
    "../x",
    "",
    "a" * 63,
    "a" * 65,
    "A" * 64,
    ("a" * 63) + "G",
    ("a" * 64) + "\n",
    "sha256/aa/" + "a" * 64,
    ("a" * 60) + "/../",
    "\u0661" * 64,
]


class Harness:
    def __init__(self, store: ContentStore, backdoor: Backdoor, url: str) -> None:
        self.store = store
        self.backdoor = backdoor
        self.url = url


@pytest.fixture(params=["fake", "s3"])
async def harness(
    request: pytest.FixtureRequest, migrated_database_url: str
) -> AsyncIterator[Harness]:
    connect = provider(migrated_database_url)
    if request.param == "fake":
        fake = FakeContentStore(connect)
        yield Harness(fake, fake, migrated_database_url)
        return
    env: S3Env = request.getfixturevalue("s3_env")
    yield Harness(S3ContentStore(env.settings, connect), env.backdoor, migrated_database_url)


def fresh(size: int = 64) -> bytes:
    return secrets.token_bytes(size)


async def test_put_returns_a_content_addressed_ref(harness: Harness) -> None:
    data = fresh()
    ref = await harness.store.put(data, "text/plain")
    assert ref == BlobRef(hashlib.sha256(data).hexdigest(), len(data), "text/plain")
    assert await harness.store.get(ref.content_hash) == data
    assert await harness.store.exists(ref.content_hash) is True


async def test_object_key_is_sha256_prefix_hash(harness: Harness) -> None:
    ref = await harness.store.put(fresh(), "application/octet-stream")
    h = ref.content_hash
    assert harness.backdoor.keys(h) == [f"sha256/{h[:2]}/{h}"]


async def test_put_twice_stores_one_object_and_one_row(harness: Harness) -> None:
    data = fresh()
    first = await harness.store.put(data, "text/plain")
    second = await harness.store.put(data, "text/plain")
    assert first == second
    assert len(harness.backdoor.keys(first.content_hash)) == 1
    rows = await ledger_rows(harness.url, first.content_hash)
    assert len(rows) == 1
    content_hash, size, media_type, stored_at = rows[0]
    assert (content_hash, size, media_type) == (first.content_hash, len(data), "text/plain")
    assert stored_at is not None


async def test_second_put_with_another_media_type_keeps_the_first_row(harness: Harness) -> None:
    data = fresh()
    first = await harness.store.put(data, "text/plain")
    second = await harness.store.put(data, "text/markdown; charset=utf-8")
    assert second.content_hash == first.content_hash
    assert second.media_type == "text/markdown; charset=utf-8"
    rows = await ledger_rows(harness.url, first.content_hash)
    assert [(row[1], row[2]) for row in rows] == [(len(data), "text/plain")]


async def test_a_second_put_moves_stored_at_and_nothing_else(harness: Harness) -> None:
    data = fresh()
    ref = await harness.store.put(data, "text/plain")
    await set_age(harness.url, ref.content_hash, timedelta(days=9))
    (before,) = await ledger_rows(harness.url, ref.content_hash)
    await harness.store.put(data, "text/markdown")
    (after,) = await ledger_rows(harness.url, ref.content_hash)
    assert after[:3] == before[:3] == (ref.content_hash, len(data), "text/plain")
    assert timedelta(days=8, hours=23) < after[3] - before[3] < timedelta(days=9, hours=1)


async def test_delete_on_a_connection_is_part_of_its_transaction(harness: Harness) -> None:
    """The caller may hold the row's lock, and a rollback keeps the row: the object is gone."""
    ref = await harness.store.put(fresh(), "text/plain")
    async with asyncio.timeout(30), provider(harness.url)() as conn:
        async with conn.transaction():
            await conn.execute(
                "SELECT 1 FROM content_objects WHERE content_hash = %s FOR UPDATE",
                (ref.content_hash,),
            )
            await harness.store.delete(ref.content_hash, conn)
            raise psycopg.Rollback
        assert harness.backdoor.keys(ref.content_hash) == []
        assert len(await ledger_rows(harness.url, ref.content_hash)) == 1
        await harness.store.delete(ref.content_hash, conn)
    assert await ledger_rows(harness.url, ref.content_hash) == []


async def test_empty_and_large_blobs(harness: Harness) -> None:
    empty = await harness.store.put(b"", "text/plain")
    assert empty.size == 0
    assert await harness.store.get(empty.content_hash) == b""
    big = fresh(1024 * 1024 + 7)
    ref = await harness.store.put(big, "application/octet-stream")
    assert ref.size == len(big)
    assert await harness.store.get(ref.content_hash) == big


async def test_get_missing_blob_raises_blob_not_found(harness: Harness) -> None:
    absent = hashlib.sha256(fresh()).hexdigest()
    with pytest.raises(BlobNotFound):
        await harness.store.get(absent)
    assert await harness.store.exists(absent) is False


async def test_get_verifies_the_hash(harness: Harness) -> None:
    data = fresh()
    ref = await harness.store.put(data, "text/plain")
    harness.backdoor.overwrite(ref.content_hash, data + b"tampered")
    with pytest.raises(ContentIntegrityError) as caught:
        await harness.store.get(ref.content_hash)
    assert data.hex() not in str(caught.value)
    # An equal-size change is caught too.
    harness.backdoor.overwrite(ref.content_hash, bytes(len(data)))
    with pytest.raises(ContentIntegrityError):
        await harness.store.get(ref.content_hash)


async def test_put_replaces_a_damaged_copy(harness: Harness) -> None:
    data = fresh()
    ref = await harness.store.put(data, "text/plain")
    harness.backdoor.overwrite(ref.content_hash, b"damaged")
    await harness.store.put(data, "text/plain")
    assert await harness.store.get(ref.content_hash) == data


async def test_delete_removes_the_blob_and_its_row_and_is_idempotent(harness: Harness) -> None:
    ref = await harness.store.put(fresh(), "text/plain")
    await harness.store.delete(ref.content_hash)
    assert await harness.store.exists(ref.content_hash) is False
    assert harness.backdoor.keys(ref.content_hash) == []
    assert await ledger_rows(harness.url, ref.content_hash) == []
    await harness.store.delete(ref.content_hash)
    with pytest.raises(BlobNotFound):
        await harness.store.get(ref.content_hash)


@pytest.mark.parametrize("bad", BAD_HASHES)
async def test_a_bad_hash_raises_value_error(harness: Harness, bad: str) -> None:
    with pytest.raises(ValueError, match="content hash"):
        await harness.store.get(bad)
    with pytest.raises(ValueError, match="content hash"):
        await harness.store.exists(bad)
    with pytest.raises(ValueError, match="content hash"):
        await harness.store.delete(bad)


@pytest.mark.parametrize(
    "media_type",
    ["", "text", "text/plain\r\nX: y", " text/plain", "text/plain ", "t/\u00e9", "a/" + "b" * 255],
)
async def test_a_bad_media_type_is_refused_before_anything_is_stored(
    harness: Harness, media_type: str
) -> None:
    data = fresh()
    with pytest.raises(ValueError, match="media type"):
        await harness.store.put(data, media_type)
    assert harness.backdoor.keys(hashlib.sha256(data).hexdigest()) == []
    assert await ledger_rows(harness.url, hashlib.sha256(data).hexdigest()) == []


async def test_put_requires_bytes(harness: Harness) -> None:
    with pytest.raises(TypeError):
        await harness.store.put("text", "text/plain")  # type: ignore[arg-type]
