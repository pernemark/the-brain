"""``ContentStore.stored``, one contract for the fake and the S3 adapter (M12-32 criterion 1).

Each test has a bucket of its own, since a listing is of all of it.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pytest

from brain.core.content_store import ContentStore, StoredBlob, object_key
from brain.core.s3_content_store import S3ContentStore
from brain.testing.fake_content_store import FakeContentStore
from tests.core.conftest import S3Env
from tests.core.content_check_support import bench_on
from tests.core.content_store_support import no_database

pytestmark = pytest.mark.anyio


@dataclass
class Listed:
    store: ContentStore
    put_key: Callable[[str, bytes], None]

    def blobs(self, count: int) -> list[StoredBlob]:
        """``count`` objects of sizes of their own, in hash order."""
        made = []
        for number in range(count):
            data = secrets.token_bytes(8 + number % 50)
            made.append((hashlib.sha256(data).hexdigest(), data))
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda one: self.put_key(object_key(one[0]), one[1]), made))
        return sorted((StoredBlob(h, len(d)) for h, d in made), key=lambda blob: blob.content_hash)

    async def walk(self, limit: int) -> tuple[list[StoredBlob], int]:
        """Every page of ``limit``: the blobs and the sum of the foreign keys."""
        blobs: list[StoredBlob] = []
        foreign, after = 0, ""
        while True:
            page = await self.store.stored(after, limit)
            assert len(page.blobs) <= limit
            blobs += page.blobs
            foreign += page.foreign
            if len(page.blobs) < limit:
                return blobs, foreign
            after = page.blobs[-1].content_hash


@pytest.fixture(params=["fake", "s3"])
async def listed(request: pytest.FixtureRequest) -> AsyncIterator[Listed]:
    if request.param == "fake":
        fake = FakeContentStore(no_database)
        yield Listed(fake, fake._objects.__setitem__)
        return
    env: S3Env = request.getfixturevalue("s3_env")
    async with bench_on(env) as bench:
        yield Listed(S3ContentStore(bench.settings, no_database), bench.put_key)


async def test_an_empty_store_lists_nothing(listed: Listed) -> None:
    page = await listed.store.stored("", 10)
    assert (page.blobs, page.foreign) == ((), 0)


async def test_pages_in_hash_order_with_sizes(listed: Listed) -> None:
    blobs = listed.blobs(7)
    for limit in (1, 3, 7, 8):
        assert await listed.walk(limit) == (blobs, 0)
    page = await listed.store.stored(blobs[2].content_hash, 2)
    assert list(page.blobs) == blobs[3:5]
    assert (await listed.store.stored(blobs[-1].content_hash, 2)).blobs == ()


async def test_foreign_keys_are_counted_once_and_others_are_not_seen(listed: Listed) -> None:
    blobs = listed.blobs(5)
    h = blobs[2].content_hash
    wrong = "00" if not h.startswith("00") else "11"
    foreign = [
        "sha256/readme",
        "sha256/00/not-a-hash",
        "sha256/zz/after every hash \u00fc",
        f"sha256/{h[:2]}/{h}.bak",
        f"sha256/{wrong}/{h}",
        f"sha256/{h[:2]}/{h.upper()}",
    ]
    outside = [
        "readme",
        f"other/sha256/{h[:2]}/{h}",
        f"sha2560/{h[:2]}/{h}",
        f"Sha256/{h[:2]}/{h}",
    ]
    for key in foreign + outside:
        listed.put_key(key, b"not ours")
    for limit in range(1, 8):
        assert await listed.walk(limit) == (blobs, len(foreign))


async def test_more_than_one_page_of_the_servers_own(listed: Listed) -> None:
    blobs = listed.blobs(1005)
    first = await listed.store.stored("", 1002)
    assert list(first.blobs) == blobs[:1002]
    assert await listed.walk(1002) == (blobs, 0)
    assert await listed.walk(1000) == (blobs, 0)


async def test_a_bad_page_request_is_refused(listed: Listed) -> None:
    with pytest.raises(ValueError, match="content hash"):
        await listed.store.stored("x", 1)
    with pytest.raises(ValueError, match="limit"):
        await listed.store.stored("", 0)
