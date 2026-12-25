"""M07-13 criteria 4 to 6: which records the ``extract`` job makes parts for, what it does when it
is cut short or runs twice at once, and what lost and broken results and parts do. Real PostgreSQL
and object store. All content is synthetic."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import content_check
from brain.core.content_store import object_key
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import parts_calc, parts_job, parts_store
from brain.extraction.anchors import PageAnchor
from brain.extraction.document import Document, Element
from brain.extraction.document_codec import encode
from brain.extraction.excerpt_calc import Excerpt, NoExcerpt
from brain.extraction.result import ExtractionResult
from tests.core.conftest import S3Env, s3_env
from tests.extraction.job_support import PLAIN, Adapter, CountingStore, World, selection
from tests.extraction.parts_support import Made, make, pages, read, rows, stored

__all__ = ["s3_env"]  # the fixture: a bucket of this session on the real store
pytestmark = pytest.mark.anyio

MIB = 1024 * 1024
FAKE = "fake@1"


def of_size(size: int) -> Document:
    """A document whose stored result is exactly ``size`` bytes."""
    whole = 500_000
    count = size // whole + 1

    def document(lengths: list[int]) -> Document:
        return Document(
            "paged",
            tuple(
                Element("text", PageAnchor(n, n), None, "x" * length)
                for n, length in enumerate(lengths, start=1)
            ),
        )

    def encoded(made: Document) -> int:
        return len(encode(ExtractionResult("0" * 64, PLAIN, "fake", "1", made)))

    lengths = [whole] * (count - 1) + [1]
    lengths[-1] += size - encoded(document(lengths))
    made = document(lengths)
    assert encoded(made) == size
    return made


class RealStore(CountingStore):
    """The real store, counting what is asked of it."""

    def __init__(self, real: S3ContentStore) -> None:
        self.real = real
        self.gets: list[str] = []
        self.puts: list[str] = []
        self.fail_put: int | None = None  # the number of the put of a part that does not happen
        self.hook: Callable[[str], Awaitable[None]] | None = None  # after each put of a part

    async def put(self, data: bytes, media_type: str) -> Any:
        part = media_type == parts_job.PARTS_MEDIA_TYPE
        if part and self.fail_put == len(self.puts):
            raise ConnectionError("cut short")
        ref = await self.real.put(data, media_type)
        if part:
            self.puts.append(ref.content_hash)
            if self.hook is not None:
                await self.hook(ref.content_hash)
        return ref

    async def get(self, content_hash: str) -> bytes:
        self.gets.append(content_hash)
        return await self.real.get(content_hash)

    async def exists(self, content_hash: str) -> bool:
        return await self.real.exists(content_hash)

    async def stored(self, after: str, limit: int) -> Any:
        return await self.real.stored(after, limit)

    async def delete(
        self, content_hash: str, conn: psycopg.AsyncConnection[Any] | None = None
    ) -> None:
        await self.real.delete(content_hash, conn)


@pytest.fixture
def real(world: World, s3_env: S3Env) -> World:
    world.store = RealStore(S3ContentStore(s3_env.settings, world.connect))
    return world


def store_of(world: World) -> RealStore:
    assert isinstance(world.store, RealStore)
    return world.store


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every result has parts, and a short text is several."""
    monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 0)
    monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", 8)


async def held(world: World, made: Made) -> list[tuple[str, int, int, str]]:
    return await rows(world, made.record)


async def extract(world: World, source: UUID, adapter: Adapter | None = None) -> Adapter:
    adapter = adapter or Adapter()
    await world.run(source, adapter)
    return adapter


async def test_the_next_run_makes_the_sets_of_what_is_there(
    real: World, caplog: pytest.LogCaptureFixture
) -> None:
    store, chosen = store_of(real), selection(FAKE)
    source = await real.source()
    current = await stored(real, of_size(MIB + 5000), source=source, selection=chosen)
    older = await stored(real, of_size(MIB + 7000), source=source, item="doc", selection=chosen)
    newer = await stored(
        real, pages("new"), source=source, item="doc", kind="changed", selection=chosen
    )
    at_bound = await stored(real, of_size(MIB), source=source, selection=chosen)
    over_bound = await stored(real, of_size(MIB + 1), source=source, selection=chosen)
    too_large = await stored(real, of_size(24 * MIB + 1), source=source, selection=chosen)
    caplog.set_level(logging.WARNING)
    store.gets.clear()
    adapter = await extract(real, source)
    assert adapter.calls == []
    for made in (current, older, over_bound):
        assert await held(real, made)
        got = await read(real, made.record, limit=10)
        assert isinstance(got, Excerpt)
        assert got.text == "x" * 10
    for made in (newer, at_bound, too_large):
        assert await held(real, made) == []
        assert await read(real, made.record) is None
    assert too_large.record.result_hash not in store.gets
    assert newer.record.result_hash not in store.gets
    warned = [r for r in caplog.records if r.msg == "extraction_results_too_large_for_parts"]
    assert [r.fields for r in warned] == [{"source_id": str(source), "results": 1}]  # type: ignore[attr-defined]
    before = await real.rows("SELECT xmin::text, * FROM extraction_parts ORDER BY 2, 3, 4")
    store.gets.clear()
    store.puts.clear()
    await extract(real, source)
    assert (store.gets, store.puts) == ([], [])
    assert await real.rows("SELECT xmin::text, * FROM extraction_parts ORDER BY 2, 3, 4") == before


async def test_a_disabled_source_gets_none(real: World, small: None) -> None:
    one = await stored(real, pages("alpha"), selection=selection(FAKE))
    await real.execute("UPDATE sources SET enabled = false WHERE id = %s", one.source)
    await extract(real, one.source)
    assert await held(real, one) == []


async def test_the_parts_are_made_although_the_job_is_to_be_retried(
    real: World, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.extraction.errors import ExtractorUnavailable

    class Out(Adapter):
        async def extract(self, request: Any) -> Any:
            raise ExtractorUnavailable

    one = await stored(real, pages("alpha"), selection=selection(FAKE))
    await real.add(one.source, "waiting")
    with pytest.raises(ExtractorUnavailable):
        await real.run(one.source, Out())
    assert await held(real, one)


async def test_after_the_time_of_a_run_no_further_result_is_begun(
    real: World, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await real.source()
    made = [await stored(real, pages(f"item {n}"), source=source) for n in range(3)]
    monkeypatch.setattr(parts_job, "PARTS_RUN_SECONDS", 0.0)

    async def done() -> int:
        return sum([bool(await held(real, one)) for one in made])

    for run in (1, 2, 3):
        await make(real, source)
        assert await done() == run


async def test_ten_minutes_are_the_time_of_a_run(
    real: World, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await real.source()
    made = [await stored(real, pages(f"item {n}"), source=source) for n in range(3)]
    clock = [1000.0]
    monkeypatch.setattr(parts_job, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    each = [300.0]  # every result of these has two parts

    async def later(_: str) -> None:
        clock[0] += each[0]

    async def done() -> int:
        return sum([bool(await held(real, one)) for one in made])

    store_of(real).hook = later
    await make(real, source)
    assert await done() == 1  # 600 seconds have passed
    each[0] = 599.0 / 4
    await make(real, source)
    assert await done() == 3  # 599 had passed when the second was begun


async def test_a_deleted_item_gets_none(real: World, small: None) -> None:
    source = await real.source()
    made = await stored(real, pages("alpha"), source=source)
    await real.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", made.asset)
    await make(real, source)
    assert await held(real, made) == []  # its text is not copied again


async def test_a_text_part_of_another_length_than_the_size_is_lost(
    real: World, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await real.source()
    made = await stored(real, pages("x" * 30), source=source)
    await make(real, source)
    # The size changed without a new format: the offsets of the parts no longer hold.
    for size in (6, 10):
        monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", size)
        assert await read(real, made.record) == NoExcerpt("result_lost")


# --- cut short and at once ------------------------------------------------------------------------

TEXT = "alpha beta gamma delta"


async def undisturbed(real: World) -> tuple[Made, list[tuple[str, int, int, str]]]:
    one = await stored(real, pages(TEXT))
    await make(real, one.source)
    wanted = await held(real, one)
    assert len(wanted) > 3
    await real.execute("DELETE FROM extraction_parts")
    store_of(real).puts.clear()
    return one, wanted


async def test_cut_short_after_each_blob_and_before_the_rows_are_committed(
    real: World, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, wanted = await undisturbed(real)
    store = store_of(real)
    for number in range(len(wanted) + 1):
        store.puts.clear()
        store.fail_put = number if number < len(wanted) else None
        if number == len(wanted):  # every blob is stored; the insert does not happen
            monkeypatch.setattr(parts_store, "_INSERT", "SELECT no_such_function()")
        with pytest.raises((ConnectionError, psycopg.errors.UndefinedFunction)):
            await make(real, one.source)
        assert len(store.puts) == number
        assert await held(real, one) == []
        assert await read(real, one.record) is None
    monkeypatch.undo()
    store.fail_put = None
    monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 0)
    monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", 8)
    await make(real, one.source)
    assert await held(real, one) == wanted


async def _waiting(world: World, how_many: int) -> None:
    async with asyncio.timeout(30):
        while True:
            ((found,),) = await world.rows(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            if found >= how_many:
                return
            await asyncio.sleep(0.02)


# A commit of new rows waits for the test: its transaction holds them, uncommitted, meanwhile.
_HOLD = (
    "CREATE FUNCTION hold_parts() RETURNS trigger LANGUAGE plpgsql AS "
    "$$ BEGIN PERFORM pg_advisory_xact_lock(613); RETURN NULL; END $$",
    "CREATE CONSTRAINT TRIGGER hold_parts AFTER INSERT ON extraction_parts "
    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hold_parts()",
)


async def _hold(world: World) -> psycopg.AsyncConnection[Any]:
    for statement in _HOLD:
        await world.execute(statement)
    holder = await psycopg.AsyncConnection.connect(world.connect.url, autocommit=True)
    await holder.execute("SELECT pg_advisory_lock(613)")
    return holder


async def two_sources(real: World) -> tuple[Made, UUID]:
    """One record that items of two sources use."""
    one = await stored(real, pages(TEXT))
    other = await real.source()
    _, revision = await real.add(other, "copy", b"copy")
    await real.execute(
        "INSERT INTO revision_extractions "
        "(revision_id, asset_id, selection, outcome, extraction_id) "
        "SELECT r.id, r.asset_id, '', 'extracted', %s FROM asset_revisions r WHERE r.id = %s",
        one.record.extraction_id,
        revision,
    )
    return one, other


@pytest.mark.parametrize("old_format", [False, True], ids=["new set", "an old format replaced"])
@pytest.mark.parametrize("second", ["before the commit", "after the commit"])
async def test_two_jobs_make_the_set_of_one_record(
    real: World, small: None, old_format: bool, second: str
) -> None:
    one, other = await two_sources(real)
    await make(real, one.source)
    wanted = await held(real, one)
    if old_format:
        await real.execute("UPDATE extraction_parts SET format = 2")
    else:
        await real.execute("DELETE FROM extraction_parts")
    # Both have chosen the record before either writes its rows.
    store, chosen, gate = store_of(real), asyncio.Event(), asyncio.Event()
    holder = await _hold(real)
    try:
        arrived = 0

        async def together(_: str) -> None:
            nonlocal arrived
            arrived += 1
            if arrived == 1:
                await chosen.wait()

        store.hook = together
        first = asyncio.create_task(make(real, one.source))
        async with asyncio.timeout(30):
            while arrived < 1:
                await asyncio.sleep(0.01)

        async def later(_: str) -> None:
            nonlocal arrived
            arrived += 1
            if arrived == 2 * len(wanted):
                await gate.wait()

        store.hook = later
        other_job = asyncio.create_task(make(real, other))
        async with asyncio.timeout(30):
            while arrived < len(wanted) + 1:
                await asyncio.sleep(0.01)
        store.hook = None
        chosen.set()
        await _waiting(real, 1)  # the first is at its commit
        if second == "before the commit":
            gate.set()
            await _waiting(real, 2)  # the second at its first row
            await holder.execute("SELECT pg_advisory_unlock(613)")
        else:
            await holder.execute("SELECT pg_advisory_unlock(613)")
            await first
            gate.set()
        await asyncio.wait_for(asyncio.gather(first, other_job), 30)
    finally:
        await holder.close()
    assert await held(real, one) == wanted
    assert isinstance(await read(real, one.record), Excerpt)


@pytest.mark.parametrize("when", ["before the first row", "after the first row"])
async def test_a_record_purged_while_its_parts_are_made(
    real: World, small: None, when: str
) -> None:
    one = await stored(real, pages(TEXT))
    store = store_of(real)

    async def purge(url: str) -> None:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            record = (one.record.extraction_id,)
            await conn.execute("DELETE FROM revision_extractions WHERE extraction_id = %s", record)
            await conn.execute("DELETE FROM extractions WHERE id = %s", record)

    if when == "before the first row":

        async def gone(_: str) -> None:
            store.hook = None
            await purge(real.connect.url)

        store.hook = gone
        await make(real, one.source)
    else:
        holder = await _hold(real)
        try:
            job = asyncio.create_task(make(real, one.source))
            await _waiting(real, 1)
            purging = asyncio.create_task(purge(real.connect.url))
            await _waiting(real, 2)  # the rows hold the record
            await holder.execute("SELECT pg_advisory_unlock(613)")
            await asyncio.wait_for(asyncio.gather(job, purging), 30)
        finally:
            await holder.close()
    assert await real.rows("SELECT 1 FROM extraction_parts") == []
    assert await real.rows("SELECT 1 FROM extractions") == []
    assert store.puts  # blobs without rows: the first purge a day later takes them


# --- lost and broken ------------------------------------------------------------------------------


async def test_a_part_whose_ledger_row_is_gone_is_made_again(real: World, small: None) -> None:
    one, wanted = await undisturbed(real)
    await make(real, one.source)
    part = wanted[1][3]
    await real.execute("DELETE FROM content_objects WHERE content_hash = %s", part)
    store_of(real).puts.clear()
    await make(real, one.source)
    assert await held(real, one) == wanted
    assert part in store_of(real).puts
    assert await real.rows("SELECT 1 FROM content_objects WHERE content_hash = %s", part)


async def test_the_bucket_check_counts_a_lost_part_as_a_lost_result(
    real: World, small: None
) -> None:
    one, wanted = await undisturbed(real)
    await make(real, one.source)
    part = wanted[1][3]
    store = store_of(real)
    async with real.connect() as conn:
        await conn.set_autocommit(True)
        await conn.execute("UPDATE content_objects SET stored_at = now() - interval '2 days'")
        async with await psycopg.AsyncConnection.connect(real.connect.url) as other:
            await store.real.delete(part, other)
            await other.rollback()  # the object is gone, its row stays
        report = await content_check.check(
            conn, store, dry_run=True, allow_missing=True, allow_unknown=True
        )
    shown = report.counts.shown()
    assert (shown["lost_results"], shown["lost_unused"]) == (1, 0)


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("gone", "result_missing"),
        ("damaged", "result_damaged"),
        ("undecodable", "result_not_decodable"),
    ],
)
async def test_a_broken_result_is_a_warning_and_the_others_get_their_parts(
    world: World,
    small: None,
    caplog: pytest.LogCaptureFixture,
    how: str,
    reason: str,
) -> None:
    source = await world.source()
    outcome = b"not a result" if how == "undecodable" else pages("broken")
    broken = await stored(world, outcome, source=source)
    others = [await stored(world, pages(f"sound {n}"), source=source) for n in range(2)]
    result_hash = broken.record.result_hash
    assert result_hash is not None
    if how == "gone":
        del world.store._objects[object_key(result_hash)]
    elif how == "damaged":
        world.store.overwrite(result_hash, b"other bytes")
    caplog.set_level(logging.WARNING)
    for _ in range(2):  # it is tried again at every run
        caplog.clear()
        await extract(world, source)
        warned = [r.fields for r in caplog.records if r.msg == "extraction_parts_not_made"]  # type: ignore[attr-defined]
        assert warned == [{"extraction_id": str(broken.record.extraction_id), "reason": reason}]
    assert await held(world, broken) == []
    for one in others:
        assert await held(world, one)


async def test_a_store_that_cannot_be_reached_fails_the_job(world: World, small: None) -> None:
    one = await stored(world, pages("alpha"))

    async def down(_: str) -> bytes:
        raise ConnectionError("down")

    world.store.get = down  # type: ignore[method-assign,assignment]
    with pytest.raises(ConnectionError):
        await make(world, one.source)
