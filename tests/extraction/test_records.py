"""The reads of ``brain.extraction.records`` (M07-2 criterion 9)."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import re
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from brain.extraction import encode, records
from brain.extraction.records import (
    RevisionExtraction,
    any_extraction_for,
    extraction_for,
    load_document,
    load_source,
    source_for,
)
from brain.extraction.result import ExtractionResult
from tests.extraction.adapter_support import Turns, bound_document
from tests.extraction.job_support import PLAIN, Adapter, World, document

pytestmark = pytest.mark.anyio

SOURCES = Path(records.__file__).parent


async def read(world: World, revision_id: UUID) -> RevisionExtraction | None:
    async with world.connect() as conn:
        return await extraction_for(conn, revision_id)


async def one(world: World) -> tuple[UUID, UUID, RevisionExtraction]:
    """A source with one extracted revision."""
    source = await world.source()
    _, revision = await world.add(source, "a")
    await world.run(source, Adapter())
    record = await read(world, revision)
    assert record is not None
    assert record.outcome == "extracted"
    return source, revision, record


async def test_nothing_for_a_deleted_asset_a_tombstone_or_an_unknown_id(world: World) -> None:
    source, revision, _ = await one(world)
    await world.delete(source, "a")
    assert await read(world, revision) is None
    await world.delete(source, "tombstone")
    assert await read(world, uuid4()) is None
    assert await world.rows("SELECT count(*) FROM revision_extractions") == [(1,)]


async def test_nothing_for_a_history_revision(world: World) -> None:
    source, revision, _ = await one(world)
    _, new = await world.add(source, "a", b"layout lines\n", kind="changed")
    assert await read(world, revision) is None
    assert await read(world, new) is None  # not reached yet


async def test_a_history_revision_has_its_own_record_and_source_when_asked_for(
    world: World,
) -> None:
    """M10-4 decision 5: an older revision is answered by the reads that say so, and by nothing
    of the current one; a deleted asset and a revision that is not fetched by none."""
    source, old, record = await one(world)
    _, new = await world.add(source, "a", b"layout lines\n", media_type="text/x-b", kind="changed")

    async with world.connect() as conn:
        assert await any_extraction_for(conn, old) == record
        assert await any_extraction_for(conn, new) is None  # not reached yet
        first, second = await source_for(conn, old), await source_for(conn, new)
        assert await source_for(conn, uuid4()) is None
    assert first is not None
    assert second is not None
    assert await load_source(world.store, first) == document("a")
    assert await load_source(world.store, second) == b"layout lines\n"
    assert (first.media_type, first.size) == (PLAIN, len(document("a")))
    assert (second.media_type, second.size) == ("text/x-b", 13)
    assert repr(first) == "<RevisionSource>"

    await world.execute(
        "UPDATE asset_revisions SET crawl_status = 'failed', content_hash = NULL, "
        "reason = 'denied' WHERE id = %s",
        new,
    )
    async with world.connect() as conn:
        assert await source_for(conn, new) is None
        assert await source_for(conn, old) == first
    await world.delete(source, "a")
    async with world.connect() as conn:
        assert await any_extraction_for(conn, old) is None
        assert await source_for(conn, old) is None


async def test_a_source_blob_that_is_gone_or_damaged_is_none(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    async with world.connect() as conn:
        found = await source_for(conn, revision)
    assert found is not None
    world.store.overwrite(found.content_hash, b"damaged")
    assert await load_source(world.store, found) is None
    await world.store.delete(found.content_hash)
    assert await load_source(world.store, found) is None
    async with world.connect() as conn:
        gone = await source_for(conn, revision)
    assert gone is not None
    assert gone.size is None


async def test_nothing_for_a_revision_that_is_not_fetched(world: World) -> None:
    _, revision, _ = await one(world)
    await world.execute(
        "UPDATE asset_revisions SET crawl_status = 'failed', content_hash = NULL, "
        "reason = 'denied' WHERE id = %s",
        revision,
    )
    assert await read(world, revision) is None


async def test_the_fields_of_a_failure_and_of_no_extractor(world: World) -> None:
    source = await world.source()
    _, failed = await world.add(source, "a")
    _, none = await world.add(source, "b", media_type=None)
    await world.run(source, Adapter(fails="corrupt"))

    record = await read(world, failed)
    assert record is not None
    assert (record.outcome, record.reason, record.extractor) == ("failed", "corrupt", "fake")
    assert record.extraction_id is not None
    assert record.result_hash is None
    assert await load_document(world.store, record) is None

    record = await read(world, none)
    assert record is not None
    assert (record.outcome, record.extraction_id, record.reason) == ("no_extractor", None, None)
    assert (record.extractor, record.extractor_version, record.result_hash) == (None, None, None)


async def test_load_document_of_a_missing_or_unreadable_blob_is_none(world: World) -> None:
    _, _, record = await one(world)
    assert await load_document(world.store, record) is not None
    garbage = await world.store.put(b"not a result", records.EXTRACTION_MEDIA_TYPE)
    pointing = dataclasses.replace(record, result_hash=garbage.content_hash)
    assert await load_document(world.store, pointing) is None

    assert record.result_hash is not None
    world.store.overwrite(record.result_hash, b"damaged")
    assert await load_document(world.store, record) is None
    await world.store.delete(record.result_hash)
    assert await load_document(world.store, record) is None


async def test_load_document_leaves_the_loop_free_while_it_decodes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, record = await one(world)
    assert record.result_hash is not None
    big = bound_document()
    result = ExtractionResult(record.result_hash, "text/plain", "fake", "1", big)
    stored = await world.store.put(encode(result), records.EXTRACTION_MEDIA_TYPE)
    turns = Turns()
    taken = turns.during(monkeypatch, records, "decode")
    async with turns.ticking():
        loaded = await load_document(
            world.store, dataclasses.replace(record, result_hash=stored.content_hash)
        )
    assert len(taken) == 1
    assert taken[0] >= 100
    assert loaded == big


async def test_the_repr_holds_no_hash(world: World) -> None:
    _, revision, record = await one(world)
    assert record.result_hash is not None
    assert repr(record) == f"RevisionExtraction(revision_id={revision}, outcome=extracted)"
    assert re.search("[0-9a-f]{64}", repr(record)) is None


async def test_extraction_id_changes_with_the_record(world: World) -> None:
    source, revision, record = await one(world)
    old = await world.rows("SELECT * FROM extractions WHERE id = %s", record.extraction_id)

    await world.run(source, Adapter())
    again = await read(world, revision)
    assert again is not None
    assert again.extraction_id == record.extraction_id

    await world.run(source, Adapter(version="2"))
    newer = await read(world, revision)
    assert newer is not None
    assert newer.extraction_id != record.extraction_id
    assert newer.extractor_version == "2"
    assert await world.rows("SELECT * FROM extractions WHERE id = %s", record.extraction_id) == old


def _strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_no_statement_updates_an_extractions_row() -> None:
    change = re.compile(r"\bupdate\s+extractions\b|\binto\s+extractions\b.*\bdo\s+update\b", re.I)
    found = [
        f"{path.name}: {text}"
        for path in SOURCES.rglob("*.py")
        for text in _strings(path)
        if change.search(text)
    ]
    assert found == []
    assert any("INSERT INTO extractions" in t for t in _strings(SOURCES / "extraction_store.py"))


def test_no_public_read_takes_a_hash() -> None:
    public = [
        value
        for name, value in vars(records).items()
        if not name.startswith("_")
        and inspect.isfunction(value)
        and value.__module__ == records.__name__
    ]
    assert {f.__name__ for f in public} == {
        "extraction_for",
        "any_extraction_for",
        "source_for",
        "load_result",
        "document_in",
        "load_document",
        "load_source",
    }
    for function in public:
        for parameter in inspect.signature(function).parameters:
            assert "hash" not in parameter, function.__name__
            assert "digest" not in parameter, function.__name__
