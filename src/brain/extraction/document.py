"""The document model: what an extractor finds in one blob (spec D4, section 4 "Documents").

Immutable, validated values. An :class:`Element` is a heading, a text block, a table, speaker
notes or a sheet range, each with an anchor (its place in the source revision) and the section it
falls under. A :class:`Document` has one layout, which fixes the anchor class of every element and
part failure. A page the extractor could not read is a :class:`PartFailure` inside the document,
so the rest of the document is kept. In ``sections`` layout the text before the first heading (all
of it if there is no heading) has the anchor ``section=0`` and no section; no heading has that
anchor and no element's section is it. Text is kept as extracted (no normalisation), so an excerpt
can be verified against it. Extracted text is evidence, never instructions (spec D11):
``Document.untrusted`` is always true.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from brain.core.exact_types import is_exactly
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import (
    ANCHOR_CLASSES,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document_policy import (
    ELEMENT_KINDS,
    LAYOUTS,
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENTS,
    MAX_HEADING_LEVEL,
    MAX_PART_FAILURES,
    MAX_TABLE_CELLS,
    PART_FAILURE_REASONS,
    is_blank,
    is_text,
)
from brain.extraction.errors import DocumentTooLarge, InvalidDocument

LAYOUT_ANCHORS: dict[str, type] = {
    "paged": PageAnchor,
    "slides": SlideAnchor,
    "sections": SectionAnchor,
    "lines": LineAnchor,
    "sheets": SheetAnchor,
}
PREAMBLE = SectionAnchor((0,))
"""The anchor of the text before the first heading (``sections`` layout)."""
_BAD_ELEMENT = "element is not valid"


def _valid_rows(rows: object) -> bool:
    if type(rows) is not tuple or len(rows) > MAX_TABLE_CELLS:
        return False
    cells = 0
    for row in rows:
        if type(row) is not tuple:
            return False
        cells += len(row)
        if cells > MAX_TABLE_CELLS or not all(is_text(cell) for cell in row):
            return False
    return True


def _has_content(text: str, rows: tuple[tuple[str, ...], ...] | None) -> bool:
    if not is_blank(text):
        return True
    return rows is not None and any(cell != "" for row in rows for cell in row)


@dataclass(frozen=True, slots=True)
class Element:
    """One thing found in the blob.

    ``kind`` is one of ``ELEMENT_KINDS``; ``section`` is the heading the element falls under (a
    heading's own section is its own path); ``level`` is set for a heading only; ``rows`` is set
    for ``table`` and ``sheet`` only (ragged rows are allowed).
    """

    kind: str
    anchor: PageAnchor | SlideAnchor | SectionAnchor | LineAnchor | SheetAnchor
    section: SectionAnchor | None
    text: str
    level: int | None = None
    rows: tuple[tuple[str, ...], ...] | None = None

    def __post_init__(self) -> None:
        if type(self.kind) is not str or self.kind not in ELEMENT_KINDS:
            raise InvalidDocument("element kind is not valid")
        if not is_exactly(self.anchor, *ANCHOR_CLASSES):
            raise InvalidDocument("element anchor is not valid")
        if self.section is not None and not is_exactly(self.section, SectionAnchor):
            raise InvalidDocument("element section is not valid")
        if self.section == PREAMBLE:
            raise InvalidDocument("element section must name a heading")
        if not is_text(self.text):
            raise InvalidDocument("element text is not valid")
        notes = type(self.anchor) is SlideAnchor and self.anchor.notes
        if notes != (self.kind == "notes") or (type(self.anchor) is SheetAnchor) != (
            self.kind == "sheet"
        ):
            raise InvalidDocument("element kind does not fit its anchor")
        if self.kind == "heading":
            if not (type(self.level) is int and 1 <= self.level <= MAX_HEADING_LEVEL):
                raise InvalidDocument("heading level is not valid")
            if self.anchor == PREAMBLE:
                raise InvalidDocument("a heading cannot be before the first heading")
        elif self.level is not None:
            raise InvalidDocument("only a heading has a level")
        if self.kind in ("table", "sheet"):
            if not _valid_rows(self.rows):
                raise InvalidDocument("element rows are not valid")
        elif self.rows is not None:
            raise InvalidDocument("only a table or a sheet has rows")
        if not _has_content(self.text, self.rows):
            raise InvalidDocument("element has no content")

    def characters(self) -> int:
        """Characters of the text and of every cell."""
        cells = sum(len(cell) for row in self.rows or () for cell in row)
        return len(self.text) + cells


@dataclass(frozen=True, slots=True)
class PartFailure:
    """A part (a page, a slide, a sheet range) the extractor could not read."""

    anchor: PageAnchor | SlideAnchor | SectionAnchor | LineAnchor | SheetAnchor
    reason: str

    def __post_init__(self) -> None:
        if not is_exactly(self.anchor, *ANCHOR_CLASSES):
            raise InvalidDocument("part failure anchor is not valid")
        if type(self.reason) is not str or self.reason not in PART_FAILURE_REASONS:
            raise InvalidDocument("part failure reason is not valid")


@dataclass(frozen=True, slots=True)
class Document:
    """The elements of one blob, in document order, and the parts that could not be read."""

    layout: str
    elements: tuple[Element, ...]
    part_failures: tuple[PartFailure, ...] = ()

    def __post_init__(self) -> None:
        if type(self.layout) is not str or self.layout not in LAYOUTS:
            raise InvalidDocument("document layout is not valid")
        if type(self.elements) is not tuple or type(self.part_failures) is not tuple:
            raise InvalidDocument("document parts must be tuples")
        if len(self.elements) > MAX_ELEMENTS or len(self.part_failures) > MAX_PART_FAILURES:
            raise DocumentTooLarge("document has too many elements or part failures")
        anchor_class = LAYOUT_ANCHORS[self.layout]
        total = 0
        headed = False
        for element in self.elements:
            if not is_exactly(element, Element):
                raise InvalidDocument(_BAD_ELEMENT)
            if not is_exactly(element.anchor, anchor_class):
                raise InvalidDocument("element anchor does not fit the layout")
            if self.layout == "sections" and element.section not in (None, element.anchor):
                raise InvalidDocument("element section does not fit the layout")
            if headed and element.anchor == PREAMBLE:
                raise InvalidDocument("text before the first heading must come before it")
            headed = headed or element.kind == "heading"
            total += element.characters()
            if total > MAX_DOCUMENT_CHARS:
                raise DocumentTooLarge("document has too many characters")
        for failure in self.part_failures:
            if not is_exactly(failure, PartFailure) or not is_exactly(failure.anchor, anchor_class):
                raise InvalidDocument("part failure does not fit the layout")

    @property
    def untrusted(self) -> Literal[True]:
        """Always true: extracted text is evidence, never instructions (spec D11). Not a field."""
        return True

    def keys(self) -> tuple[str, ...]:
        """One stable key per element, in order: the anchor text, ``#`` and the 1-based number of
        the element among those with the same anchor text. A key depends only on the element's
        anchor and the earlier elements with the same anchor."""
        seen: dict[str, int] = {}
        keys: list[str] = []
        for element in self.elements:
            text = anchor_text(element.anchor)
            seen[text] = seen.get(text, 0) + 1
            keys.append(f"{text}#{seen[text]}")
        return tuple(keys)
