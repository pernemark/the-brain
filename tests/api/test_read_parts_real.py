"""``GET /read`` of large documents (M10-15 criteria 1 and 9): a PDF of 1,000 pages and a workbook
of 200,000 cells made here, through the production extractors, and the two documents whose places
cost most. Real PostgreSQL, S3 and Tika. All content is synthetic.

With ``-s`` it prints the times and the load, which the pull request gives."""

from __future__ import annotations

import asyncio
import importlib
import io
import os
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest

from brain.config import Settings
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import (
    Anchor,
    Document,
    Excerpt,
    PageAnchor,
    SheetAnchor,
    adapters,
    anchor_text,
    excerpt_at,
    extract_job,
    parts_calc,
)
from brain.extraction.records import document_in
from brain.testing import services
from tests.api.item_support import FAKE, Item, ItemWorld, item_world
from tests.api.parts_support import (
    LIMIT,
    TEXT_PART,
    Given,
    parts,
    recorded,
    result_hash,
    result_size,
    text_of,
)
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider
from tests.extraction import tika_inputs
from tests.extraction.codec_memory import WIDE
from tests.extraction.job_support import job
from tests.extraction.parts_memory import _cells

pytestmark = pytest.mark.anyio

SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIB = 1024 * 1024


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


async def extracted(w: ItemWorld, media_type: str, content: bytes) -> tuple[Item, Document, str]:
    """An item through the extract job with the production adapters, its document decoded from the
    whole result, and that result's hash."""
    item = await w.item("large", content, media_type, revision="v1")
    settings = Settings(tika_endpoint=services.require(services.TIKA_URL))
    env = replace(w.extraction.env, settings=settings)
    await extract_job.build_handler(env, adapters.production_extractors(settings))(job(w.source))
    whole = await result_hash(w, item)
    result = await w.extraction.store.get(whole)
    assert len(result) > MIB
    document = document_in(result)
    assert document is not None
    return item, document, whole


async def read_whole(w: ItemWorld, item: Item, document: Document, name: str) -> None:
    """The pieces join to the text, each asking for at most two parts of it and the failures."""
    w.store.gets.clear()
    begun = time.perf_counter()
    found = await w.pieces(item, LIMIT)
    taken = time.perf_counter() - begun
    print(
        f"\n{name}: {len(found)} pieces in {taken:.2f} s, {len(w.store.gets)} parts, "
        f"load {os.getloadavg()[0]:.1f}"
    )
    assert "".join(found) == text_of(document)
    assert len(w.store.gets) <= 3 * len(found)


async def same(w: ItemWorld, item: Item, document: Document, anchor: Anchor) -> None:
    """A place through the route is what ``excerpt_at`` gives of the decoded document."""
    want = excerpt_at(document, anchor, limit=LIMIT)
    assert want is not None
    assert want.anchor is not None
    own = await parts(w, item)
    w.store.gets.clear()

    body = await w.body(item, range=anchor_text(anchor), limit=str(LIMIT))

    (result,) = body["results"]
    assert (body["status"], result["content"], body["next"]) == ("ok", want.text, want.next)
    assert body["missing"] == [
        {"anchor": anchor_text(failure.anchor), "reason": failure.reason}
        for failure in want.failures
    ]
    assert result["asset"] == str(item.asset)
    assert result["citation"] == {
        "link": "https://example.test/large",
        "revision": "v1",
        "revision_id": str(item.revision_id),
        "captured_at": "2026-01-02T03:04:05.000006Z",
        "anchor": anchor_text(want.anchor),
    }
    assert len(set(w.store.gets) & {*own["text"]}) <= 8


def line(page: int) -> str:
    return f"page {page} " + " ".join(f"word{page}x{n}" for n in range(330))


async def test_a_pdf_of_1000_pages(w: ItemWorld) -> None:
    content = tika_inputs.pdf([line(n) for n in range(1, 1001)])
    item, document, whole = await extracted(w, tika_inputs.PDF, content)
    await read_whole(w, item, document, "pdf")
    assert whole not in w.store.gets
    # A range over the first cut between two parts of the text, and the edges.
    at = cut = 0
    for element in document.elements:
        assert isinstance(element.anchor, PageAnchor)
        at += len(text_of(Document(document.layout, (element,)))) + 2
        if at > TEXT_PART:
            cut = element.anchor.first
            break
    assert cut > 2
    for first, last in ((1, 1), (500, 500), (1000, 1000), (cut - 2, cut + 2)):
        await same(w, item, document, PageAnchor(first, last))
        assert whole not in w.store.gets


async def test_a_workbook_of_200_000_cells(w: ItemWorld) -> None:
    """Every second row is empty."""
    openpyxl: Any = importlib.import_module("openpyxl")  # untyped
    made = openpyxl.Workbook(write_only=True)
    sheet = made.create_sheet("Figures")
    for row in range(1, 20_001):
        sheet.append([f"r{row:05d}c{column}" if row % 2 else None for column in range(1, 11)])
    saved = io.BytesIO()
    made.save(saved)
    item, document, whole = await extracted(w, SHEET, saved.getvalue())
    await read_whole(w, item, document, "workbook")
    assert whole not in w.store.gets
    for anchor in (
        SheetAnchor("Figures", 1, 1, 1, 10),
        SheetAnchor("Figures", 10_001, 1, 10_051, 10),
        SheetAnchor("Figures", 1, 3, 20_000, 3),
    ):
        await same(w, item, document, anchor)
        assert whole not in w.store.gets


def names(sheets: int, filler: str) -> tuple[Any, Anchor]:
    """A sheet for each element, its name the longest there is, and the place of the last one."""

    def name(number: int) -> str:
        return f"{number:05d}".ljust(255, filler)

    return lambda: _cells(sheets, name), SheetAnchor(name(sheets), 1, 1, 1_048_576, 2)


DEAREST: dict[str, tuple[Any, Anchor]] = {
    "200,000 elements that all stand there": (
        lambda: _cells(200_000, lambda _: "S"),
        SheetAnchor("S", 1, 1, 1_048_576, 16_384),
    ),
    # Its result is over the 24 MiB up to which the job makes parts: the bound is lifted for it.
    "14,000 sheets, 55 parts": names(14_000, WIDE),
    # As many names as 64 parts hold, of a result that is under that bound.
    "59,000 sheets, 63 parts": names(59_000, "n"),
}


@pytest.mark.parametrize(("make", "anchor"), DEAREST.values(), ids=DEAREST)
async def test_the_dearest_places(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch, make: Any, anchor: Anchor
) -> None:
    """Criterion 9: idle, and with a second read of the same place at work. The time runs from the
    first statement of the request to its answer; the hold bound of a run is 10 seconds."""
    monkeypatch.setattr(parts_calc, "PARTS_TO_BYTES", 100 * MIB)
    document = make()
    item = await w.item("large", b"large", FAKE)
    await w.extract(None, Given({b"large": document}))
    own = await parts(w, item)
    want = excerpt_at(document, anchor, limit=LIMIT)
    assert isinstance(want, Excerpt)
    begun: list[float] = []

    async def before(_: str) -> None:
        begun.append(time.perf_counter())

    w.factory.inner, _ = recorded(w.extraction.connect.url, before)
    where = anchor_text(anchor)

    async def one() -> float:
        body = await w.body(item, range=where, limit=str(LIMIT))
        assert (body["results"][0]["content"], body["next"]) == (want.text, want.next)
        return time.perf_counter() - begun[0]

    size, load = result_size(document) / MIB, os.getloadavg()[0]
    print(f"\n{size:.1f} MiB, {len(own['elements'])} parts, load {load:.1f}")
    for at_once in (1, 2):
        times = []
        for _ in range(3):
            begun.clear()
            w.store.gets.clear()
            times.append(max(await asyncio.gather(*(one() for _ in range(at_once)))))
            assert len(w.store.gets) <= at_once * (len(own["elements"]) + 8)
        print(f"  {at_once} at once: {', '.join(f'{taken:.2f}' for taken in times)} s")
