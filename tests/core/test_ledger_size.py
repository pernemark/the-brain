"""M12-94: after a ``put`` the ledger holds the size of the bytes that were put, also for an object
that was cut, adopted by the bucket check and healed. Real PostgreSQL and S3; synthetic data."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.content_ledger import record
from brain.core.content_store import blob_ref, object_key
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import NoExcerpt, encode, parts_calc, text_for
from brain.extraction.result import ExtractionResult
from tests.core.conftest import S3Env
from tests.core.content_check_support import Bench, bench_on
from tests.extraction.job_support import PLAIN, World
from tests.extraction.parts_support import make, pages, rows, stored

pytestmark = pytest.mark.anyio

MIB = 1024 * 1024
WHOLE = 1_000_000


@pytest.fixture
async def bench(s3_env: S3Env) -> AsyncIterator[Bench]:
    async with bench_on(s3_env) as made:
        yield made


class Recording(S3ContentStore):
    gets: list[str]

    async def get(self, content_hash: str) -> bytes:
        self.gets.append(content_hash)
        return await super().get(content_hash)


def world_on(bench: Bench) -> tuple[World, Recording]:
    world = World(bench.url)
    store = Recording(bench.settings, world.connect)
    store.gets = []
    world.store = store  # type: ignore[assignment]
    return world, store


async def adopted_cut(bench: Bench, data: bytes) -> str:
    """The object of ``data`` cut to its first bytes and without a row, then adopted by the bucket
    check with the size that the bucket lists."""
    content_hash = hashlib.sha256(data).hexdigest()
    bench.put_key(object_key(content_hash), data[:100])
    await bench.check(allow_unknown=True)
    assert await size_of(bench, content_hash) == 100
    return content_hash


async def size_of(bench: Bench, content_hash: str) -> int:
    ((size,),) = await bench.execute(
        "SELECT size FROM content_objects WHERE content_hash = %s", content_hash
    )
    return int(size)


async def test_a_put_of_an_adopted_cut_object_sets_its_size(bench: Bench) -> None:
    data = b"synthetic line\n" * 100
    content_hash = await adopted_cut(bench, data)

    await bench.hooked().put(data, "text/plain")

    assert await size_of(bench, content_hash) == len(data)
    assert await bench.hooked().get(content_hash) == data


async def test_a_healed_source_over_the_bound_is_too_large_and_not_loaded(bench: Bench) -> None:
    data = b"synthetic line\n" * 100
    content_hash = await adopted_cut(bench, data)
    world, store = world_on(bench)
    source = await world.source()
    _, revision = await world.add(source, "item", data, media_type=PLAIN)

    async with world.connect() as conn:
        read = await text_for(
            conn,
            store,
            revision,
            None,
            limit=WHOLE,
            max_failures=10,
            max_result_bytes=len(data),
            max_source_bytes=len(data) - 1,
        )

    assert read == NoExcerpt("too_large")
    assert content_hash not in store.gets


async def test_a_healed_result_over_one_mib_gets_its_parts(bench: Bench) -> None:
    result = encode(ExtractionResult("0" * 64, PLAIN, "fake", "1", pages(*["x" * 500_000] * 3)))
    assert len(result) > parts_calc.PARTS_FROM_BYTES
    content_hash = await adopted_cut(bench, result)
    world, _ = world_on(bench)
    made = await stored(world, result)
    assert made.record.result_hash == content_hash

    await make(world, made.source)

    assert await rows(world, made.record)


class _Statements:
    """A connection provider that records what is sent."""

    def __init__(self, bench: Bench) -> None:
        self.world = World(bench.url)
        self.sent: list[str] = []

    @contextlib.asynccontextmanager
    async def __call__(self) -> AsyncIterator[Any]:
        async with self.world.connect() as conn:
            execute = conn.execute

            async def recorded(query: Any, *args: Any, **kwargs: Any) -> Any:
                self.sent.append(str(query))
                return await execute(query, *args, **kwargs)

            conn.execute = recorded  # type: ignore[method-assign]
            yield conn


async def test_a_put_whose_row_has_the_right_size_names_no_size(bench: Bench) -> None:
    """Criterion 3: two statements for a new object and for one that is put again, and the
    right on ``size`` is not asked for."""
    sent = _Statements(bench)
    store = S3ContentStore(bench.settings, sent)

    for _ in range(2):
        sent.sent.clear()
        await store.put(b"synthetic", "text/plain")
        assert len(sent.sent) == 2
        assert sent.sent[0].startswith("UPDATE content_objects SET stored_at")
        assert sent.sent[1].startswith("INSERT INTO content_objects")
        assert "SET size" not in sent.sent[1]


async def test_two_puts_of_a_wrong_row_at_once_both_end_with_the_size(bench: Bench) -> None:
    data = b"synthetic line\n" * 100
    content_hash = await adopted_cut(bench, data)
    world = World(bench.url)
    ref = blob_ref(data, "text/plain")

    async with asyncio.timeout(30):
        await asyncio.gather(record(world.connect, ref), record(world.connect, ref))

    assert await size_of(bench, content_hash) == len(data)
