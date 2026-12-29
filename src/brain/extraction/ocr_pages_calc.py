"""Which pages of a PDF need OCR, and the blocks of a document with what OCR read (M07-6 decision 4;
pure: no I/O).

A page needs it if its text of the ordinary route has fewer than ``MIN_PAGE_CHARS`` characters
that are not white space. Only text inside the page's ``div`` counts, so the bookmarks, which Tika
puts after the last page, do not hide a scan there. What OCR read takes the place of a page only
where it read text on a page that needed it: every other page keeps its blocks, and a page from
which OCR read nothing keeps what it had.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from brain.extraction.document_policy import MAX_DOCUMENT_CHARS, MAX_ELEMENTS
from brain.extraction.tika_block_calc import Block
from brain.extraction.tika_blocks_calc import Reader

MIN_PAGE_CHARS = 10


@dataclass(frozen=True, slots=True)
class Merged:
    blocks: list[Block]
    cut: Block | None
    unread: frozenset[int]  # pages that needed OCR and were not read
    read: frozenset[int]  # pages that needed OCR and were read


def _characters(block: Block) -> int:
    if block.rows is not None:
        return sum(len(cell) for row in block.rows for cell in row)
    return len(block.text or "")


def _visible(block: Block) -> int:
    """Characters that are not white space; a block over the element bound has plenty."""
    if block.rows is not None:
        return sum(len("".join(cell.split())) for row in block.rows for cell in row)
    return MIN_PAGE_CHARS if block.text is None else len("".join(block.text.split()))


def _cut_page(reader: Reader) -> int | None:
    cut = reader.cut
    return None if cut is None else cut.page or max(1, cut.pages_seen)


def pages_needing_ocr(reader: Reader) -> tuple[int, ...]:
    """The pages, in their order, that have next to no text. Pages from where the reading stopped
    were not looked at."""
    counts: dict[int, int] = {}
    for block in reader.blocks:
        if block.page is not None:
            counts[block.page] = counts.get(block.page, 0) + _visible(block)
    cut = _cut_page(reader)
    end = reader.pages if cut is None else cut - 1
    return tuple(page for page in range(1, end + 1) if counts.get(page, 0) < MIN_PAGE_CHARS)


def _order(block: Block) -> tuple[int, bool]:
    """Where a block stands: a page's own blocks, then what follows it outside every page."""
    return (block.page or block.pages_seen, block.page is None)


def merge_ocr(reader: Reader, needed: Sequence[int], ocr: Reader | None) -> Merged:
    """The blocks of the ordinary route ``reader`` with those OCR read for the ``needed`` pages.
    ``ocr`` is ``None`` when OCR was not asked or gave no answer."""
    wanted = frozenset(needed)
    read: frozenset[int] = frozenset()
    found: list[Block] = []
    if ocr is not None:
        cut = _cut_page(ocr)
        read = frozenset(p for p in wanted & ocr.ocr_pages if cut is None or p < cut)
        found = [b for b in ocr.blocks if b.page in read and _visible(b)]
    replaced = {block.page for block in found}
    merged = sorted([b for b in reader.blocks if b.page not in replaced] + found, key=_order)
    kept, over = _bounded(merged)
    return Merged(kept, over or reader.cut, wanted - read, read)


def _bounded(blocks: list[Block]) -> tuple[list[Block], Block | None]:
    """The blocks that fit in a document, and the first that does not."""
    characters = 0
    for index, block in enumerate(blocks):
        characters += _characters(block)
        if index >= MAX_ELEMENTS or characters > MAX_DOCUMENT_CHARS:
            return blocks[:index], block
    return blocks, None
