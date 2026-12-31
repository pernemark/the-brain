"""Excerpts of real extractions (M07-7 criteria 1 to 4): the ``extract`` job on real PostgreSQL
and S3 with the real extractors, Docling's child and the Tika server included. Every file is made
here and every word is invented."""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pptx
import pytest
from docx import Document as new_docx
from docx.oxml.ns import qn
from pptx.util import Inches

from brain.config import Settings
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import (
    Anchor,
    Document,
    FoundExcerpt,
    LineAnchor,
    NoExcerpt,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
    excerpt_for,
    extract_job,
    extraction_for,
    load_document,
    parse_anchor,
    stands_at,
)
from brain.extraction import docling_wire as wire
from brain.search import combined_search
from brain.search.chunks_calc import CHUNK_CHARS, MAX_CHUNKS, chunk_document
from brain.search.place_calc import places
from brain.testing import services
from tests.core.conftest import S3Env, s3_env
from tests.extraction import docling_inputs, ocr_inputs, tika_inputs
from tests.extraction.child_adapter import production_extractors as with_child
from tests.extraction.job_support import World, job

__all__ = ["s3_env"]  # the fixture: a bucket of this session on the real store
pytestmark = pytest.mark.anyio

WHOLE = 1_000_000


@dataclass
class Stored:
    world: World
    revision: UUID
    content_hash: str
    document: Document

    async def read(self, anchor: Anchor) -> FoundExcerpt | NoExcerpt:
        async with self.world.connect() as conn:
            return await excerpt_for(conn, self.world.store, self.revision, anchor, limit=WHOLE)

    async def text(self, anchor: Anchor) -> str:
        found = await self.read(anchor)
        assert isinstance(found, FoundExcerpt), found
        assert found.excerpt.next is None
        return found.excerpt.text


@pytest.fixture
def real(world: World, s3_env: S3Env) -> World:
    world.settings = Settings(tika_endpoint=services.require(services.TIKA_URL))
    world.store = S3ContentStore(s3_env.settings, world.connect)  # type: ignore[assignment]
    return world


async def extracted(world: World, media_type: str, content: bytes) -> Stored:
    """One item through the ``extract`` job with the production adapters."""
    source = await world.source()
    _, revision = await world.add(source, "item", content, media_type=media_type)
    extractors = with_child(world.settings)
    await extract_job.build_handler(world.env, extractors)(job(source))
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    assert record.outcome == "extracted", record
    document = await load_document(world.store, record)
    assert document is not None
    [row] = await world.rows("SELECT content_hash FROM asset_revisions WHERE id = %s", revision)
    return Stored(world, revision, row[0], document)


# --- the files ------------------------------------------------------------------------------------


def deck() -> bytes:
    """Five slides: the second without text, the third hidden, a table on the fourth, notes on
    the first and the fifth."""
    made = pptx.Presentation()

    def titled(title: str, body: str | None, notes: str | None) -> Any:
        slide = made.slides.add_slide(made.slide_layouts[1 if body else 5])
        slide.shapes.title.text = title
        if body:
            slide.placeholders[1].text = body
        if notes:
            frame = slide.notes_slide.notes_text_frame
            assert frame is not None
            frame.text = notes
        return slide

    titled("Orchard plan", "Apples come first", "Speak about apples")
    made.slides.add_slide(made.slide_layouts[6])
    titled("Cellar rules", "Keep pears cool", None)._element.set("show", "0")
    box = (Inches(1), Inches(3), Inches(6), Inches(1))
    table = titled("Harvest count", None, None).shapes.add_table(2, 2, *box).table
    for number, word in enumerate(("quince", "seven", "medlar", "eleven")):
        table.cell(number // 2, number % 2).text = word
    titled("Winter work", "Prune in February", "Mention the ladders")
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def word() -> bytes:
    made = new_docx()
    made.add_paragraph("Opening words.")
    made.add_heading("Orchards", 1)
    made.add_paragraph("Apples grow in rows.")
    made.add_heading("Pears", 2)
    made.add_paragraph("Pears grow on walls.")
    made.add_heading("Cellars", 1)
    made.add_paragraph("Cellars stay dark.")
    broken = made.add_table(rows=2, cols=2)
    properties = broken.rows[0].cells[0]._tc.get_or_add_tcPr()
    properties.append(properties.makeelement(qn("w:gridSpan"), {qn("w:val"): "x"}))
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def workbook() -> bytes:
    data: dict[tuple[int, int], object] = {
        (1, 1): "fruit",
        (1, 2): "count",
        (2, 1): "quince",
        (2, 2): 7,
        (6, 4): "tool",
        (6, 5): "where",
        (7, 4): "ladder",
        (7, 5): "barn",
    }
    other: dict[tuple[int, int], object] = {(1, 1): "elsewhere", (2, 1): "entirely"}
    return docling_inputs.workbook([("Data", data, False), ("Other", other, False)])


MARKDOWN = b"# Orchards\n\nApples grow in rows\nand in squares.\n\n## Pears\n\nPears like walls.\n"
HTML = (
    b"<html><body>\n<h1>Cellars</h1>\n<p>Cellars stay dark.</p>\n"
    b"<p>Doors stay shut.</p>\n</body></html>\n"
)
CODE = b"def prune(tree):\n    return tree.shorter()\n\n\ndef pick(tree):\n    return tree.fruit\n"
PDF_PAGES = tika_inputs.THREE_PAGES

FILES: dict[str, tuple[str, bytes]] = {
    "deck": (wire.PPTX, deck()),
    "pdf": (tika_inputs.PDF, tika_inputs.pdf(PDF_PAGES)),
    "word": (wire.DOCX, word()),
    "workbook": (wire.XLSX, workbook()),
    "markdown": ("text/markdown", MARKDOWN),
    "html": ("text/html", HTML),
    "code": ("text/x-python", CODE),
}


# --- criterion 1: a slide deck --------------------------------------------------------------------


def said_by_python_pptx(blob: bytes) -> list[tuple[list[str], str | None]]:
    """For each slide of the stored file, its texts and its notes, as ``python-pptx`` reads it."""
    slides: list[tuple[list[str], str | None]] = []
    for slide in pptx.Presentation(io.BytesIO(blob)).slides:
        texts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                texts += [p.text for p in shape.text_frame.paragraphs]
            if shape.has_table:
                table = shape.table
                texts += [cell.text for row in table.rows for cell in row.cells]
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        slides.append(([t for t in texts if t], None if notes is None else notes.text))
    return slides


async def test_each_slide_gives_its_own_text_and_its_notes_apart(real: World) -> None:
    stored = await extracted(real, *FILES["deck"])
    slides = said_by_python_pptx(await real.store.get(stored.content_hash))
    assert [bool(texts) for texts, _ in slides] == [True, False, True, True, True]
    assert [notes is not None for _, notes in slides] == [True, False, False, False, True]
    everything = [word for texts, notes in slides for word in (*texts, *([notes] if notes else []))]

    for number, (texts, notes) in enumerate(slides, start=1):
        anchor = SlideAnchor(number, False)
        if not texts:
            empty = await stored.read(anchor)  # M07-19: the slide is named as without text
            assert isinstance(empty, FoundExcerpt)
            assert empty.excerpt.text == ""
            assert [(f.anchor, f.reason) for f in empty.excerpt.failures] == [(anchor, "no_text")]
        else:
            found = await stored.text(anchor)
            assert all(own in found for own in texts)
            assert not [other for other in everything if other not in texts and other in found]
        if notes is None:
            assert await stored.read(SlideAnchor(number, True)) == NoExcerpt("nothing_there")
        else:
            assert await stored.text(SlideAnchor(number, True)) == notes
        places = [SlideAnchor(n, noted) for n in range(1, 6) for noted in (False, True)]
        for quote in texts:
            assert [p for p in places if stands_at(stored.document, p, quote)] == [anchor]
        if notes is not None:
            noted = SlideAnchor(number, True)
            assert [p for p in places if stands_at(stored.document, p, notes)] == [noted]


# --- criterion 2: a PDF with a text layer ---------------------------------------------------------


async def test_each_page_of_a_pdf_gives_the_text_it_was_made_from(real: World) -> None:
    stored = await extracted(real, *FILES["pdf"])

    for number, words in enumerate(PDF_PAGES, start=1):
        assert await stored.text(PageAnchor(number, number)) == words
        assert stands_at(stored.document, PageAnchor(number, number), words)
    found = await stored.read(PageAnchor(2, 3))
    assert isinstance(found, FoundExcerpt)
    assert found.excerpt.text == f"{PDF_PAGES[1]}\n\n{PDF_PAGES[2]}"
    assert found.excerpt.anchor == PageAnchor(2, 3)


# --- criterion 3: the other types -----------------------------------------------------------------


async def test_word_gives_sections_and_says_which_table_is_missing(real: World) -> None:
    stored = await extracted(real, *FILES["word"])

    assert await stored.text(SectionAnchor((0,))) == "Opening words."
    orchards = await stored.text(SectionAnchor((1,)))
    assert orchards == ("Orchards\n\nApples grow in rows.\n\nPears\n\nPears grow on walls.")
    assert await stored.text(SectionAnchor((1, 1))) == "Pears\n\nPears grow on walls."
    cellars = await stored.read(SectionAnchor((2,)))
    assert isinstance(cellars, FoundExcerpt)
    assert cellars.excerpt.text == "Cellars\n\nCellars stay dark."
    assert cellars.excerpt.failures == (PartFailure(SectionAnchor((2,)), "unsupported"),)


async def test_a_workbook_gives_the_tables_of_a_range_on_its_sheet(real: World) -> None:
    stored = await extracted(real, *FILES["workbook"])
    assert len(stored.document.elements) == 3

    found = await stored.read(SheetAnchor("Data", 2, 2, 6, 4))

    assert isinstance(found, FoundExcerpt)
    assert found.excerpt.text == "fruit\tcount\nquince\t7\n\ntool\twhere\nladder\tbarn"
    assert found.excerpt.anchor == SheetAnchor("Data", 1, 1, 7, 5)
    other = await stored.text(SheetAnchor("Other", 1, 1, 9, 9))
    assert other == "elsewhere\nentirely"


@pytest.mark.parametrize(
    ("name", "line", "words"),
    [
        ("markdown", 4, "and in squares."),
        ("markdown", 8, "Pears like walls."),
        ("html", 4, "Doors stay shut."),
        ("code", 6, "    return tree.fruit"),
    ],
)
async def test_text_sources_give_their_lines(real: World, name: str, line: int, words: str) -> None:
    stored = await extracted(real, *FILES[name])

    found = await stored.read(LineAnchor(line, line))

    assert isinstance(found, FoundExcerpt)
    assert words in found.excerpt.text
    covered = found.excerpt.anchor
    assert isinstance(covered, LineAnchor)
    assert covered.first <= line <= covered.last
    assert stands_at(stored.document, covered, words)


# --- criterion 4: search and excerpt agree --------------------------------------------------------


@pytest.mark.parametrize("name", list(FILES))
async def test_every_place_of_every_chunk_stands_there(real: World, name: str) -> None:
    """M07-7 criterion 4 and M08-21 criterion 1: a passage cites one place of a chunk of slides,
    sections or sheet ranges, or the range of a chunk of pages or lines. No chunk is skipped."""
    document = (await extracted(real, *FILES[name])).document
    checked = 0
    for limit in (CHUNK_CHARS, 20):
        chunks, cut = chunk_document(document, limit=limit, max_chunks=MAX_CHUNKS)
        assert not cut
        for chunk in chunks:
            if document.layout in ("paged", "lines"):
                assert chunk.starts == ()
                cited = [(combined_search._anchor(chunk.anchors), chunk.body)]
            else:
                assert len(chunk.starts) == len(chunk.anchors)
                cited = [
                    (parse_anchor(anchor), text)
                    for anchor, text in places(chunk.anchors, chunk.body, list(chunk.starts))
                ]
            for anchor, text in cited:
                if not text.strip():
                    continue
                assert anchor is not None
                assert stands_at(document, anchor, text), (anchor, text)
                checked += 1
    assert checked >= 3


async def test_each_scanned_page_gives_an_excerpt_at_its_page_that_read_opens(real: World) -> None:
    """M07-6 criterion 2, the "done when" of M07: a word of a scanned page is at that page."""
    stored = await extracted(real, tika_inputs.PDF, ocr_inputs.six_languages())
    for number, (_, words) in enumerate(ocr_inputs.LANGUAGES.values(), start=1):
        found = await stored.read(PageAnchor(number, number))
        assert isinstance(found, FoundExcerpt), found
        assert found.excerpt.anchor == PageAnchor(number, number)
        for word_read in words:
            assert word_read in found.excerpt.text
        assert await stored.text(found.excerpt.anchor) == found.excerpt.text
        assert stands_at(stored.document, found.excerpt.anchor, words[0])
        assert not stands_at(stored.document, PageAnchor(number % 6 + 1, number % 6 + 1), words[0])
