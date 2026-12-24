"""What the bucket check does when it does not refuse (M12-32 criteria 2 to 4, and 9), on real
PostgreSQL and the S3 stand-in. Synthetic content only.

The bucket and the ledger of a test also share a few other blobs, so that decision 5 lets it run.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest

from brain.core import content_check
from brain.core.content_check_calc import Counts
from brain.core.content_store import object_key
from brain.core.s3_content_store import S3ContentStore
from brain.extraction.records import extraction_for, load_document
from tests.core.conftest import S3Env
from tests.core.content_check_support import Bench, bench_on
from tests.extraction.job_support import Adapter, World, document

pytestmark = pytest.mark.anyio


@pytest.fixture
async def bench(s3_env: S3Env) -> AsyncIterator[Bench]:
    async with bench_on(s3_env) as made:
        yield made


def done(counts: Counts, **expected: int) -> None:
    shown = counts.shown()
    nothing = dict.fromkeys(("adopted", "lost_results", "lost_sources", "lost_unused"), 0)
    assert {name: shown[name] for name in [*nothing, *expected]} == {**nothing, **expected}


async def test_an_object_without_a_row_gets_one(bench: Bench) -> None:
    await bench.blobs(3)
    data = secrets.token_bytes(57)
    content_hash = bench.object_only(data)
    report = await bench.check()
    assert report.refused == ()
    done(report.counts, adopted=1, objects=4, rows=3, foreign=0)
    [row] = await bench.execute(
        "SELECT size, media_type, now() - stored_at < interval '1 minute' FROM content_objects "
        "WHERE content_hash = %s",
        content_hash,
    )
    assert row == (57, "application/octet-stream", True)
    await bench.agree()


@pytest.mark.parametrize("referred", [False, True])
async def test_a_purge_a_day_later_deletes_an_adopted_object_that_nothing_names(
    bench: Bench, referred: bool
) -> None:
    others = await bench.blobs(3)
    for other in others:
        await bench.revision_of(other)
    content_hash = bench.object_only()
    if referred:
        await bench.revision_of(content_hash)
    await bench.check()
    assert await bench.purge_a_day_later() == (0 if referred else 1)
    assert (content_hash in bench.objects()) is referred
    assert (content_hash in await bench.hashes()) is referred
    await bench.agree()


async def test_foreign_keys_are_counted_and_never_adopted_or_touched(bench: Bench) -> None:
    [known] = await bench.blobs(1)
    for key in (f"sha256/{known[:2]}/{known}.bak", "sha256/readme", "other/thing"):
        bench.put_key(key)
    keys = bench.keys()
    done((await bench.check()).counts, foreign=2, objects=1, rows=1)
    assert bench.keys() == keys
    assert await bench.hashes() == {known}


async def test_rows_without_an_object_are_counted_by_what_names_them(bench: Bench) -> None:
    await bench.blobs(3)
    source, result, unused = await bench.rows_only(3)
    await bench.revision_of(source)
    await bench.execute(
        "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, "
        "status, result_hash) VALUES (%s, 'text/plain', 'fake', '1', 'extracted', %s)",
        "0" * 64,
        result,
    )
    report = await bench.check()
    done(report.counts, lost_sources=1, lost_results=1, lost_unused=1, rows=6, objects=3)
    assert await bench.hashes() & {source, result, unused} == set()
    await bench.agree()


async def test_only_rows_a_day_old_are_touched(bench: Bench) -> None:
    await bench.blobs(3)
    [young] = await bench.rows_only(1, timedelta(hours=23))
    [old] = await bench.rows_only(1, timedelta(hours=25))
    done((await bench.check()).counts, lost_unused=1)
    assert young in await bench.hashes()
    assert old not in await bench.hashes()


async def test_a_dry_run_writes_nothing_and_a_second_run_finds_nothing(bench: Bench) -> None:
    await bench.blobs(3)
    bench.objects_only(2)
    await bench.rows_only(2)
    before = await bench.snapshot()
    planned = (await bench.check(dry_run=True)).counts
    done(planned, adopted=2, lost_unused=2, objects=5, rows=5)
    assert await bench.snapshot() == before
    assert (await bench.check()).counts.shown() == planned.shown()
    done((await bench.check()).counts, objects=5, rows=5)
    await bench.agree()


async def test_both_sides_are_read_in_pages(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(content_check, "CHECK_PAGE", 3)
    await bench.blobs(20)
    bench.objects_only(8)
    lost = await bench.rows_only(8)
    done((await bench.check()).counts, adopted=8, lost_unused=8, objects=28, rows=28)
    assert await bench.hashes() & set(lost) == set()
    await bench.agree()


async def test_a_lost_result_is_made_again_and_a_lost_source_can_be_put_back(bench: Bench) -> None:
    world = World(bench.url)
    store = S3ContentStore(bench.settings, world.connect)
    world.store = store  # type: ignore[assignment]  # the real adapter for the fake
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(source, Adapter())
    await bench.blobs(3)
    [(source_hash,)] = await world.rows("SELECT content_hash FROM asset_revisions")
    [(result_hash,)] = await world.rows("SELECT result_hash FROM extractions")

    async def readable() -> bool:
        async with world.connect() as conn:
            record = await extraction_for(conn, revision)
        assert record is not None
        return await load_document(store, record) is not None

    await bench.execute("UPDATE content_objects SET stored_at = now() - interval '2 days'")
    bench.delete_object(result_hash)
    done((await bench.check()).counts, lost_results=1)
    assert result_hash not in await bench.hashes()
    await world.run(source, Adapter())
    assert await readable()
    await bench.agree()

    await bench.execute("UPDATE content_objects SET stored_at = now() - interval '2 days'")
    bench.delete_object(source_hash)
    done((await bench.check()).counts, lost_sources=1)
    assert source_hash not in await bench.hashes()
    bench.put_key(object_key(source_hash), document("a"))  # "from a backup"
    done((await bench.check()).counts, adopted=1)
    assert await store.get(source_hash) == document("a")
    await bench.agree()
