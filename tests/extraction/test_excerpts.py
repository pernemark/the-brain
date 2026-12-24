"""The read of a revision's excerpt (M07-7 criterion 7), on real PostgreSQL and the fake store.
Synthetic words only."""

from __future__ import annotations

import dataclasses
import logging
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.extraction import (
    Anchor,
    Document,
    Element,
    ExtractionRequest,
    ExtractionResult,
    FoundExcerpt,
    LineAnchor,
    NoExcerpt,
    PageAnchor,
    SheetAnchor,
    encode,
    excerpt_calc,
    excerpt_for,
    excerpts,
    extraction_for,
    records,
)
from tests.extraction.adapter_support import Turns, bound_document
from tests.extraction.job_support import PLAIN, Adapter, World

pytestmark = pytest.mark.anyio


async def read(
    world: World, revision: UUID, anchor: Anchor, **options: Any
) -> FoundExcerpt | NoExcerpt:
    async with world.connect() as conn:
        return await excerpt_for(
            conn, world.store, revision, anchor, **{"limit": 100_000, **options}
        )


async def extracted(world: World, adapter: Adapter | None = None) -> tuple[UUID, UUID]:
    """(source, revision) of one extracted item whose line 1 says ``alpha``."""
    source = await world.source()
    _, revision = await world.add(source, "alpha")
    await world.run(source, adapter or Adapter())
    return source, revision


async def stored(world: World, document: Document) -> UUID:
    """The revision of an item whose extraction record gives ``document``."""

    class Built(Adapter):
        async def extract(self, request: ExtractionRequest) -> Document:
            return document

    _, revision = await extracted(world, Built())
    return revision


async def test_the_excerpt_comes_with_the_record_it_was_taken_from(world: World) -> None:
    _, revision = await extracted(world)
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None

    found = await read(world, revision, LineAnchor(1, 1), limit=3)

    assert isinstance(found, FoundExcerpt)
    assert found.extraction_id == record.extraction_id
    assert (found.excerpt.text, found.excerpt.next) == ("alp", 3)
    rest = await read(world, revision, LineAnchor(1, 1), start=3)
    assert isinstance(rest, FoundExcerpt)
    assert rest.excerpt.text == "ha"


async def test_each_reason_for_no_excerpt(world: World) -> None:
    line = LineAnchor(1, 1)
    source = await world.source()
    _, pending = await world.add(source, "pending")
    assert await read(world, pending, line) == NoExcerpt("not_extracted")
    assert await read(world, uuid4(), line) == NoExcerpt("not_extracted")

    await world.run(source, Adapter(fails="corrupt"))
    assert await read(world, pending, line) == NoExcerpt("extraction_failed", "corrupt")

    _, unknown = await world.add(source, "unknown", media_type="application/x-nothing")
    await world.run(source, Adapter(fails="corrupt"))
    assert await read(world, unknown, line) == NoExcerpt("no_extractor")

    _, revision = await extracted(world)
    assert await read(world, revision, LineAnchor(9, 9)) == NoExcerpt("nothing_there")
    assert await read(world, revision, PageAnchor(1, 1)) == NoExcerpt("nothing_there")
    assert await read(world, revision, line, start=99) == NoExcerpt("nothing_there")
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.result_hash is not None
    await world.store.delete(record.result_hash)
    assert await read(world, revision, line) == NoExcerpt("result_lost")


async def test_a_deleted_asset_and_an_older_revision_give_nothing(world: World) -> None:
    source, first = await extracted(world)
    _, second = await world.add(source, "alpha", b"layout lines\nat lines=1\ntext beta\n")
    await world.run(source, Adapter())
    newer = await read(world, second, LineAnchor(1, 1))
    assert isinstance(newer, FoundExcerpt)
    assert newer.excerpt.text == "beta"
    assert await read(world, first, LineAnchor(1, 1)) == NoExcerpt("not_extracted")

    await world.delete(source, "alpha")

    assert await read(world, second, LineAnchor(1, 1)) == NoExcerpt("not_extracted")


@pytest.mark.parametrize("bad", [{"limit": 0}, {"start": -1}])
async def test_a_bad_range_is_refused_before_anything_is_read(
    world: World, bad: dict[str, int]
) -> None:
    with pytest.raises(ValueError, match=r"^start must be"):
        await read(world, uuid4(), LineAnchor(1, 1), **bad)
    assert world.store.gets == []


async def test_the_loop_stays_free_while_a_document_at_the_bounds_is_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, revision = await extracted(world)
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.result_hash is not None
    result = ExtractionResult(record.result_hash, PLAIN, "fake", "1", bound_document())
    big = await world.store.put(encode(result), records.EXTRACTION_MEDIA_TYPE)

    async def rerouted(conn: Any, revision_id: UUID) -> records.RevisionExtraction:
        return dataclasses.replace(record, result_hash=big.content_hash)

    monkeypatch.setattr(excerpts, "extraction_for", rerouted)
    turns = Turns()
    cut = excerpt_calc.excerpt_at
    taken: list[int] = []

    def counted(*args: Any, **options: Any) -> Any:
        before = turns.count
        made = cut(*args, **options)
        taken.append(turns.count - before)
        return made

    monkeypatch.setattr(excerpts, "excerpt_at", counted)

    async with turns.ticking():
        found = await read(world, revision, PageAnchor(1, 1), limit=10)

    assert isinstance(found, FoundExcerpt)
    assert found.excerpt.next is not None
    assert len(taken) == 1
    assert taken[0] > 0


async def test_no_repr_log_or_error_holds_text_a_sheet_name_or_a_hash(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    anchor = SheetAnchor("SheetCanary", 1, 1, 1, 1)
    document = Document("sheets", (Element("sheet", anchor, None, "", rows=(("TextCanary",),)),))
    revision = await stored(world, document)
    caplog.set_level(logging.DEBUG, logger="brain")
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.result_hash is not None

    found = await read(world, revision, anchor)
    with pytest.raises(ValueError, match=r"^start must be") as refused:
        await read(world, revision, anchor, limit=0)

    assert isinstance(found, FoundExcerpt)
    assert found.excerpt.text == "TextCanary"
    logged = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("brain"))
    said = f"{found!r} {found.excerpt!r} {refused.value!r} {logged}"
    for secret in ("TextCanary", "SheetCanary", record.result_hash):
        assert secret not in said
