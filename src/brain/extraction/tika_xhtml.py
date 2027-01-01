"""Reading the XHTML Tika answers into a document (M07-4 decisions 6 and 7).

The text is untrusted. It goes through ``defusedxml`` only, with every DTD, entity and external
reference refused, fed in slices with a turn of the event loop between them; no tree is built.
``head``, ``script``, ``style`` and ``object`` are dropped, so no metadata enters the document.

Layout: ``paged`` for a PDF whose body has a ``div`` of class ``page`` (page *n* is the *n*-th of
them), ``slides`` for a presentation with a slide container (``div`` of class ``slide``, as for
``.ppt``, or ``slide-content``, as for ``.pptx``; notes are a ``div`` of class ``notes`` or
``slide-notes``), else ``sections``. A mail, a text document or any other type is ``sections``
whatever its attachments hold, and an embedded document inside a PDF or a presentation gives no
page or slide of its own. Tika 4.3.0 marks no notes of a ``.pptx`` and no slide of an ``.odp``.
In the paged and slides layouts, text outside every page or slide is not extracted: each run of it
is one ``unsupported`` part failure at the page or slide before it. A page of a PDF that has no
element is ``no_text`` or ``ocr_unreadable`` (``textless_pages_calc``), and a slide without one of
its own ``no_text`` (``textless_slides_calc``): the text of the slide master and the slide's header
and footer, which stay elements, are not its own, and text outside every slide is no failure of the
slide before it. Text that OCR read takes the place of the pages that needed it
(``ocr_pages_calc``).

The blocks are collected first, since the layout is known only at the end. The bounds count every
block, so before the first one that would pass them the reader stops and records the rest as one
``too_large`` part failure at its anchor.
"""

from __future__ import annotations

from dataclasses import replace

from defusedxml.ElementTree import DefusedXMLParser

from brain.extraction.anchor_calc import SectionNumbering
from brain.extraction.anchors import (
    MAX_PAGE,
    MAX_SLIDE,
    PageAnchor,
    SectionAnchor,
    SlideAnchor,
)
from brain.extraction.document import PREAMBLE, Document, Element, PartFailure
from brain.extraction.document_policy import (
    MAX_PART_FAILURES,
)
from brain.extraction.line_blocks_calc import SLICE_BYTES
from brain.extraction.ocr_pages_calc import merge_ocr, pages_needing_ocr
from brain.extraction.slices import breathe
from brain.extraction.textless_pages_calc import with_textless_pages
from brain.extraction.textless_slides_calc import slides_with_text, with_textless_slides
from brain.extraction.tika_block_calc import Block
from brain.extraction.tika_blocks_calc import Reader
from brain.extraction.tika_policy import numbered_layout

_YIELD_BLOCKS = 500


class _Builder:
    """The elements and part failures of the collected blocks, in one layout."""

    def __init__(self, layout: str) -> None:
        self.layout = layout
        self.elements: list[Element] = []
        self.own: list[Element] = []  # those that are not the master's
        self.beside: set[PartFailure] = set()  # of text outside every page or slide
        self.failures: list[PartFailure] = []
        self.done = False
        self.cut_page: int | None = None
        self.cut_slide: int | None = None
        self._numbering = SectionNumbering()
        self._section: SectionAnchor | None = None
        self._outside: PageAnchor | SlideAnchor | None = None

    def add(self, block: Block, *, cut: bool) -> None:
        if self.done:
            return
        anchor: PageAnchor | SlideAnchor | SectionAnchor
        section: SectionAnchor | None = None
        inside = True
        past = False
        if self.layout == "paged":
            number = block.page if block.page is not None else max(1, block.pages_seen)
            inside, past = block.page is not None, number > MAX_PAGE
            anchor = PageAnchor(min(number, MAX_PAGE), min(number, MAX_PAGE))
        elif self.layout == "slides":
            number = block.slide if block.slide is not None else max(1, block.slides_seen)
            inside, past = block.slide is not None, number > MAX_SLIDE
            anchor = SlideAnchor(min(number, MAX_SLIDE), block.notes and inside)
        else:
            if block.level is not None:
                self._section = SectionAnchor(self._numbering.path(block.level))
            section = self._section
            anchor = section or PREAMBLE
        if cut or past:
            self._stop(anchor)
        elif not inside:
            assert not isinstance(anchor, SectionAnchor)
            if anchor != self._outside:
                self._outside = anchor
                self._fail(anchor, "unsupported")
                self.beside.add(PartFailure(anchor, "unsupported"))
        elif block.text is None:
            self._outside = None
            self._fail(anchor, "too_large")
        else:
            self._outside = None
            element = _element(block, anchor, section)
            self.elements.append(element)
            if not block.master:
                self.own.append(element)

    def _fail(self, anchor: PageAnchor | SlideAnchor | SectionAnchor, reason: str) -> None:
        if len(self.failures) >= MAX_PART_FAILURES - 1:
            self._stop(anchor)  # the last place is kept for the rest of the document
        else:
            self.failures.append(PartFailure(anchor, reason))

    def _stop(self, anchor: PageAnchor | SlideAnchor | SectionAnchor) -> None:
        self.done = True
        if isinstance(anchor, PageAnchor):
            self.cut_page = anchor.first
        elif isinstance(anchor, SlideAnchor):
            self.cut_slide = anchor.number
        self.failures.append(PartFailure(anchor, "too_large"))


def _element(
    block: Block,
    anchor: PageAnchor | SlideAnchor | SectionAnchor,
    section: SectionAnchor | None,
) -> Element:
    assert block.text is not None
    if type(anchor) is SlideAnchor and anchor.notes:
        rows = "\n".join("\t".join(row) for row in block.rows or ())
        return Element("notes", anchor, section, block.text or rows.strip())
    if block.rows is not None:
        return Element("table", anchor, section, "", None, block.rows)
    if block.level is not None:
        return Element("heading", anchor, section, block.text, block.level)
    return Element("text", anchor, section, block.text)


async def parse_xhtml(body: bytes, essence: str) -> Reader:
    """The blocks of one XHTML answer about content of type ``essence``. Raises for anything that
    is not plain, well-formed XML (the guard records ``extractor_error``)."""
    text = body.decode("utf-8")
    reader = Reader(numbered_layout(essence))
    parser = DefusedXMLParser(
        target=reader, forbid_dtd=True, forbid_entities=True, forbid_external=True
    )
    for start in range(0, len(text), SLICE_BYTES):
        parser.feed(text[start : start + SLICE_BYTES])
        await breathe()
    parser.close()
    return reader


async def _built(layout: str, blocks: list[Block], cut: Block | None) -> _Builder:
    builder = _Builder(layout)
    for index, block in enumerate(blocks, start=1):
        builder.add(block, cut=False)
        if index % _YIELD_BLOCKS == 0:
            await breathe()
    if cut is not None:
        builder.add(cut, cut=True)
    return builder


async def document_of(reader: Reader, ocr: Reader | None = None) -> Document:
    """The document of an answer of the ordinary route; ``ocr`` is the answer of the OCR preset,
    or ``None``. A page of a PDF that needs OCR takes its text from ``ocr``; without it, such a
    page is ``ocr_unreadable``."""
    layout = "paged" if reader.pages else "slides" if reader.slides else "sections"
    needed = pages_needing_ocr(reader) if layout == "paged" else ()
    merged = merge_ocr(reader, needed, ocr)
    builder = await _built(layout, merged.blocks, merged.cut)
    failures = tuple(builder.failures)
    if layout == "paged":
        failures = with_textless_pages(
            builder.elements,
            failures,
            reader.pages,
            builder.cut_page,
            unread=merged.unread,
            read=merged.read,
        )
    elif layout == "slides":
        failures = with_textless_slides(
            slides_with_text(builder.own),
            failures,
            reader.slides,
            builder.cut_slide,
            builder.beside,
        )
    return Document(layout, tuple(builder.elements), failures)


async def image_document(reader: Reader) -> Document:
    """The document of an image that OCR read: one page."""
    one = [replace(block, page=1, pages_seen=1) for block in reader.blocks]
    cut = None if reader.cut is None else replace(reader.cut, page=1, pages_seen=1)
    builder = await _built("paged", one, cut)
    failures = with_textless_pages(builder.elements, tuple(builder.failures), 1, builder.cut_page)
    return Document("paged", tuple(builder.elements), failures)
