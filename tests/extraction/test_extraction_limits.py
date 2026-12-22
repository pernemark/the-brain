"""The deployment limits in the record key (M07-3 criteria 2, 3 and 12), on a real database."""

from __future__ import annotations

import asyncio

import pytest

from brain.extraction import adapters, extract_job
from brain.extraction.document import Document
from brain.extraction.extractor import ExtractionRequest, Extractor
from brain.extraction.records import extraction_for, load_document
from brain.extraction.result import ExtractionFailure
from tests.extraction.job_support import Adapter, World, job, selection

pytestmark = pytest.mark.anyio

RECORDS = (
    "SELECT status, reason, max_item_bytes, timeout_ms FROM extractions "
    "ORDER BY max_item_bytes NULLS FIRST, timeout_ms"
)
LINKS = (
    "SELECT revision_id, extraction_id, updated_at FROM revision_extractions ORDER BY revision_id"
)


def resized(world: World, max_item_bytes: int) -> None:
    world.settings = world.settings.model_copy(update={"max_item_bytes": max_item_bytes})


class Slow(Adapter):
    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        await asyncio.sleep(0.2)
        return await super().extract(request)


async def test_raising_a_limit_re_extracts_a_limit_failure(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    limit = world.settings.max_item_bytes
    resized(world, 5)
    await world.run(source, Adapter())
    assert world.store.gets == []
    assert await world.links() == {
        revision: ("failed", "too_large", selection("fake@1", max_bytes=5))
    }
    assert await world.rows(RECORDS) == [("failed", "too_large", 5, 300_000)]

    resized(world, limit)
    await world.run(source, Adapter())
    assert await world.links() == {revision: ("extracted", None, selection("fake@1"))}
    both = [("extracted", None, None, None), ("failed", "too_large", 5, 300_000)]
    assert await world.rows(RECORDS) == both

    adapter = Adapter()
    before = await world.rows(LINKS)
    await world.run(source, adapter)
    assert adapter.calls == []
    assert await world.rows(LINKS) == before

    resized(world, 5)  # a record without limits still holds
    await world.run(source, adapter)
    assert adapter.calls == []
    assert (await world.links())[revision][0] == "extracted"
    assert await world.rows(RECORDS) == both


async def test_raising_the_timeout_re_extracts_a_timeout(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    monkeypatch.setattr(extract_job, "EXTRACT_TIMEOUT", 0.05)
    await world.run(source, Slow())
    assert await world.links() == {
        revision: ("failed", "timeout", selection("fake@1", timeout_ms=50))
    }
    size = world.settings.max_item_bytes
    assert await world.rows(RECORDS) == [("failed", "timeout", size, 50)]

    monkeypatch.setattr(extract_job, "EXTRACT_TIMEOUT", 2.0)
    await world.run(source, Slow())
    assert await world.links() == {
        revision: ("extracted", None, selection("fake@1", timeout_ms=2000))
    }
    assert await world.rows(RECORDS) == [
        ("extracted", None, None, None),
        ("failed", "timeout", size, 50),
    ]


async def test_an_adapters_own_too_large_keeps_the_limits(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source, Adapter(fails="too_large"))
    size = world.settings.max_item_bytes
    assert await world.rows(RECORDS) == [("failed", "too_large", size, 300_000)]


@pytest.mark.parametrize("which", ["size", "timeout"])
async def test_a_limit_change_reuses_what_does_not_depend_on_it(
    world: World, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    source = await world.source()
    _, good = await world.add(source, "good")
    _, bad = await world.add(source, "bad", b"fail corrupt")
    _, none = await world.add(source, "none", media_type=None)
    await world.run(source, Adapter())
    links = {row[0]: row[1:] for row in await world.rows(LINKS)}
    records = await world.rows(RECORDS)
    world.store.gets.clear()

    if which == "size":
        resized(world, world.settings.max_item_bytes - 1)
    else:
        monkeypatch.setattr(extract_job, "EXTRACT_TIMEOUT", 299.0)
    adapter = Adapter()
    await world.run(source, adapter)

    assert adapter.calls == []
    assert world.store.gets == []
    assert await world.rows(RECORDS) == records
    after = {row[0]: row[1:] for row in await world.rows(LINKS)}
    for revision in (good, bad):
        assert after[revision][0] == links[revision][0]
        assert after[revision][1] > links[revision][1]
    assert after[none] == links[none]


async def test_every_claimed_family_is_extracted_end_to_end(world: World) -> None:
    claimed = {
        "text/plain": b"one\n\ntwo\n",
        "text/x-python": b"def f():\n    return 1\n",
        "text/markdown": b"# Title\n\nbody\n",
        "text/html": b"<h1>Title</h1><p>body</p>\n",
    }
    source = await world.source()
    revisions = {}
    for media_type, content in claimed.items():
        _, revisions[media_type] = await world.add(
            source, media_type, content, media_type=media_type
        )
    _, pdf = await world.add(source, "pdf", b"%PDF-1.7\n", media_type="application/pdf")
    extractors = adapters.production_extractors(world.settings)
    selected: list[Extractor] = []
    for media_type in claimed:
        [only] = extractors.candidates(media_type)
        selected.append(only.adapter)
    handler = extract_job.build_handler(world.env, extractors)
    await handler(job(source))

    outcomes = {key: value[0] for key, value in (await world.links()).items()}
    assert outcomes == {**dict.fromkeys(revisions.values(), "extracted"), pdf: "no_extractor"}
    for adapter, (media_type, content) in zip(selected, claimed.items(), strict=True):
        async with world.connect() as conn:
            record = await extraction_for(conn, revisions[media_type])
        assert record is not None
        expected = await adapter.extract(ExtractionRequest(content, media_type))
        assert await load_document(world.store, record) == expected
