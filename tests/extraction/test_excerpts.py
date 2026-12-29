"""The read of a revision's excerpt (M07-7 criterion 7), on real PostgreSQL and the fake store.
Synthetic words only."""

from __future__ import annotations

import dataclasses
import logging
import threading
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.extraction import (
    Anchor,
    Document,
    Element,
    Excerpt,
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
    text_for,
)
from tests.extraction.adapter_support import Turns, bound_document
from tests.extraction.job_support import PLAIN, Adapter, World, document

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


async def test_an_older_revision_is_given_when_asked_for(world: World) -> None:
    source, first = await extracted(world)
    _, second = await world.add(source, "alpha", b"layout lines\nat lines=1\ntext beta\n")
    await world.run(source, Adapter())

    older = await read(world, first, LineAnchor(1, 1), older=True)
    newer = await read(world, second, LineAnchor(1, 1), older=True)

    assert isinstance(older, FoundExcerpt)
    assert isinstance(newer, FoundExcerpt)
    assert (older.excerpt.text, newer.excerpt.text) == ("alpha", "beta")
    await world.delete(source, "alpha")
    for revision in (first, second):
        assert await read(world, revision, LineAnchor(1, 1), older=True) == NoExcerpt(
            "not_extracted"
        )


async def test_a_result_over_the_size_is_not_loaded(world: World) -> None:
    _, revision = await extracted(world)
    line = LineAnchor(1, 1)
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    [(size,)] = await world.rows(
        "SELECT size FROM content_objects WHERE content_hash = %s", record.result_hash
    )
    assert isinstance(await read(world, revision, line, max_bytes=size), FoundExcerpt)
    world.store.gets.clear()

    assert await read(world, revision, line, max_bytes=size - 1) == NoExcerpt("too_large")
    await world.execute("DELETE FROM content_objects WHERE content_hash = %s", record.result_hash)
    assert await read(world, revision, line, max_bytes=size) == NoExcerpt("result_lost")
    assert world.store.gets == []


async def test_a_result_is_decoded_and_cut_in_one_call_of_the_given_work(world: World) -> None:
    """So that a caller can bound how many documents are in memory at once."""
    _, revision = await extracted(world)
    given: list[object] = []

    async def work(function: Any, value: Any) -> Any:
        given.append(value)
        return function(value)

    found = await read(world, revision, LineAnchor(1, 1), work=work)

    assert isinstance(found, FoundExcerpt)
    assert [type(one) for one in given] == [bytes]


# --- the text of a revision (M10-4 decision 4) ----------------------------------------------------

BIG = 1_000_000
BOUNDS = {"limit": BIG, "max_failures": 100, "max_result_bytes": BIG, "max_source_bytes": BIG}


async def whole(
    world: World, revision: UUID, anchor: Anchor | None = None, **options: Any
) -> Excerpt | NoExcerpt:
    async with world.connect() as conn:
        return await text_for(conn, world.store, revision, anchor, **{**BOUNDS, **options})


SOURCE = b"\xef\xbb\xbfone\r\n\r\n\r\nfour\n"


@pytest.mark.parametrize(
    ("media_type", "lines", "exact"),
    [
        ("text/plain; charset=latin-1", True, True),
        ("Text/Markdown", True, True),
        ("application/json", True, True),
        ("text/html", True, False),
        ("text/x-unknown", True, False),
        ("application/octet-stream", True, False),
        ("application/pdf", False, False),
        ("application/x-ndjson", False, False),
        (None, False, False),
    ],
)
async def test_which_types_have_source_text(
    world: World, media_type: str | None, lines: bool, exact: bool
) -> None:
    """No extraction has run: what is given comes from the source bytes."""
    source = await world.source()
    _, revision = await world.add(source, "item", SOURCE, media_type=media_type)

    at = await whole(world, revision, LineAnchor(2, 9))
    everything = await whole(world, revision)

    if lines:
        assert at == Excerpt("\r\n\r\nfour\n", LineAnchor(2, 4), (), None)
        assert await whole(world, revision, LineAnchor(5, 5)) == NoExcerpt("nothing_there")
    else:
        assert at == NoExcerpt("nothing_there")
    if exact:
        assert everything == Excerpt("one\r\n\r\n\r\nfour\n", None, (), None)
        assert await whole(world, revision, PageAnchor(1, 1)) == NoExcerpt("not_extracted")
    else:
        assert everything == NoExcerpt("not_extracted")


async def test_the_text_of_an_older_document_is_given_too(world: World) -> None:
    """A document of a format without source text: what is given is its own extraction."""
    kind = "application/x-brain-fake"
    source = await world.source()
    _, first = await world.add(source, "item", document("alpha"), media_type=kind)
    await world.run(source, Adapter(essences=(kind,)))
    _, second = await world.add(source, "item", document("beta"), media_type=kind)
    await world.run(source, Adapter(essences=(kind,)))

    for revision, text in ((first, "alpha"), (second, "beta")):
        found = await whole(world, revision)
        assert isinstance(found, Excerpt)
        assert found.text == text


async def test_the_source_text_is_bounded_and_can_be_lost(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "item", SOURCE)
    assert await whole(world, revision, limit=4, start=0) == Excerpt("one\r", None, (), 4)
    assert await whole(world, revision, start=99) == NoExcerpt("nothing_there")
    assert isinstance(await whole(world, revision, max_source_bytes=len(SOURCE)), Excerpt)
    world.store.gets.clear()
    for anchor in (None, LineAnchor(1, 1)):
        small = await whole(world, revision, anchor, max_source_bytes=len(SOURCE) - 1)
        assert small == NoExcerpt("too_large")
    assert world.store.gets == []
    _, binary = await world.add(source, "binary", b"a\x00b")
    assert await whole(world, binary) == NoExcerpt("not_text")
    assert await whole(world, binary, LineAnchor(1, 1)) == NoExcerpt("not_text")

    [(key,)] = await world.rows("SELECT content_hash FROM asset_revisions WHERE id = %s", revision)
    world.store.overwrite(key, b"damaged")
    assert await whole(world, revision) == NoExcerpt("source_lost")
    await world.store.delete(key)
    assert await whole(world, revision) == NoExcerpt("source_lost")
    assert await whole(world, uuid4()) == NoExcerpt("not_extracted")


async def test_a_result_and_a_source_are_held_to_a_bound_each(world: World) -> None:
    """The lines and the whole of a source text need no room for a result, an extracted text none
    for its source."""
    source = await world.source()
    _, plain = await world.add(source, "plain", SOURCE)
    _, page = await world.add(source, "page", document("alpha"), media_type="text/html")
    await world.run(source, Adapter(essences=("text/html",)))

    no_result: dict[str, Any] = {"max_result_bytes": 0}
    no_source: dict[str, Any] = {"max_source_bytes": 0}
    assert isinstance(await whole(world, plain, **no_result), Excerpt)
    assert isinstance(await whole(world, page, LineAnchor(1, 1), **no_result), Excerpt)
    assert isinstance(await whole(world, page, **no_source), Excerpt)
    world.store.gets.clear()
    assert await whole(world, plain, **no_source) == NoExcerpt("too_large")
    assert await whole(world, page, LineAnchor(1, 1), **no_source) == NoExcerpt("too_large")
    assert await whole(world, page, **no_result) == NoExcerpt("too_large")
    assert world.store.gets == []


async def test_source_text_is_decoded_and_cut_off_the_loop(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    _, revision = await world.add(source, "item", b"one\ntwo\n")
    threads: list[int] = []
    for name in ("decode_text", "lines_at", "piece_of"):
        real = getattr(excerpts, name)

        def noted(*args: Any, _real: Any = real) -> Any:
            threads.append(threading.get_ident())
            return _real(*args)

        monkeypatch.setattr(excerpts, name, noted)

    assert await whole(world, revision, LineAnchor(2, 2)) == Excerpt(
        "two\n", LineAnchor(2, 2), (), None
    )

    assert len(threads) == 3
    assert threading.get_ident() not in threads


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


@pytest.mark.parametrize(
    "media_type", ["text/plain", "text/markdown", "text/html", "text/x-python"]
)
async def test_the_extracted_text_is_never_the_source(world: World, media_type: str) -> None:
    """M10-20: without an extraction there is none; no source byte is asked of the store."""
    source = await world.source()
    _, revision = await world.add(source, "item", SOURCE, media_type=media_type)
    world.store.gets.clear()
    for anchor in (None, LineAnchor(1, 1)):
        assert await whole(world, revision, anchor, extracted=True) == NoExcerpt("not_extracted")
    assert world.store.gets == []
