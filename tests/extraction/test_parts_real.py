"""M07-13 criterion 2: large files made here, extracted by the real extractors (Tika, and Docling's
child) and read from their parts: the whole in pieces, and places, each as ``excerpt_at`` gives it
of the decoded document. Real PostgreSQL, S3 and Tika. All content is synthetic.

With ``-s`` it prints the parts, the times and the load, which the pull request gives."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import extract_job, parts_calc
from brain.extraction.anchors import Anchor, PageAnchor, SheetAnchor
from brain.extraction.document import Document
from brain.extraction.excerpt_calc import Excerpt, excerpt_at
from brain.extraction.records import (
    RevisionExtraction,
    extraction_for,
    load_document,
    load_result,
)
from brain.extraction.text_calc import element_text
from brain.testing import services
from tests.core.conftest import S3Env, s3_env
from tests.extraction import docling_inputs, tika_inputs
from tests.extraction.child_adapter import production_extractors as with_child
from tests.extraction.job_support import World, job
from tests.extraction.parts_support import make, read, rows

__all__ = ["s3_env"]  # the fixture: a bucket of this session on the real store
pytestmark = pytest.mark.anyio

SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIB = 1024 * 1024


@pytest.fixture
def real(world: World, s3_env: S3Env) -> World:
    world.settings = Settings(tika_endpoint=services.require(services.TIKA_URL))
    world.store = S3ContentStore(s3_env.settings, world.connect)  # type: ignore[assignment]
    return world


@dataclass
class Large:
    world: World
    source: UUID
    record: RevisionExtraction
    document: Document


async def extracted(world: World, media_type: str, content: bytes) -> Large:
    """One item through the ``extract`` job with the production adapters, its parts included."""
    source = await world.source()
    _, revision = await world.add(source, "item", content, media_type=media_type)
    extractors = with_child(world.settings)
    await extract_job.build_handler(world.env, extractors)(job(source))
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.outcome == "extracted", record.reason
    document = await load_document(world.store, record)
    assert document is not None
    return Large(world, source, record, document)


async def same_as_the_document(large: Large, anchor: Anchor) -> None:
    want = excerpt_at(large.document, anchor, limit=100_000)
    assert want is not None
    begun = time.perf_counter()
    got = await read(large.world, large.record, anchor)
    print(f"  one place {anchor}: {time.perf_counter() - begun:.3f} s")
    assert got == want


async def whole(large: Large) -> None:
    held: list[str] = []
    start: int | None = 0
    begun = time.perf_counter()
    while start is not None:
        got = await read(large.world, large.record, start=start)
        assert isinstance(got, Excerpt)
        held.append(got.text)
        start = got.next
    print(f"  whole in {len(held)} pieces: {time.perf_counter() - begun:.2f} s")
    assert "".join(held) == "\n\n".join(element_text(e) for e in large.document.elements)


async def figures(large: Large, name: str) -> None:
    """The parts of the record, and the time to make them again."""
    result = await load_result(large.world.store, large.record)
    assert result is not None
    assert len(result) > parts_calc.PARTS_FROM_BYTES
    made = await rows(large.world, large.record)
    kinds = {kind: sum(row[0] == kind for row in made) for kind in parts_calc.KINDS}
    ((size,),) = await large.world.rows(
        "SELECT sum(size) FROM content_objects WHERE content_hash IN "
        "(SELECT part_hash FROM extraction_parts)"
    )
    await large.world.execute("DELETE FROM extraction_parts")
    begun = time.perf_counter()
    await make(large.world, large.source)
    taken = time.perf_counter() - begun
    assert await rows(large.world, large.record) == made
    print(
        f"\n{name}: stored {len(result) / MIB:.1f} MiB, parts {kinds} of {size / MIB:.1f} MiB, "
        f"made in {taken:.2f} s, load {os.getloadavg()[0]:.1f}"
    )


def _line(page: int) -> str:
    return f"page {page} " + " ".join(f"word{page}x{n}" for n in range(330))


async def test_a_pdf_of_1000_pages_of_text(real: World) -> None:
    large = await extracted(
        real, tika_inputs.PDF, tika_inputs.pdf([_line(n) for n in range(1, 1001)])
    )
    assert large.document.layout == "paged"
    await figures(large, "pdf")
    await whole(large)
    for page in (1, 500, 1000):
        await same_as_the_document(large, PageAnchor(page, page))
    # A range of pages over a cut between two text parts.
    at, cut = 0, 0
    for element in large.document.elements:
        end = at + len(element_text(element))
        if at < parts_calc.TEXT_PART_CHARS <= end:
            assert isinstance(element.anchor, PageAnchor)
            cut = element.anchor.first
        at = end + 2
    assert cut > 2
    await same_as_the_document(large, PageAnchor(cut - 2, cut + 2))


async def test_a_workbook_of_200_000_cells_half_of_its_rows_empty(real: World) -> None:
    cells: dict[tuple[int, int], object] = {
        (row, column): f"r{row:05d}c{column}"
        for row in range(1, 20_001, 2)
        for column in range(1, 11)
    }
    large = await extracted(real, SHEET, docling_inputs.workbook([("Figures", cells, False)]))
    assert large.document.layout == "sheets"
    await figures(large, "workbook")
    await whole(large)
    for row in (1, 10_001, 19_999):
        await same_as_the_document(large, SheetAnchor("Figures", row, 1, row, 10))
    await same_as_the_document(large, SheetAnchor("Figures", 1, 3, 20_000, 3))
