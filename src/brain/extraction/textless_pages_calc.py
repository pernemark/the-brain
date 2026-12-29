"""The pages of a PDF from which no text was read (M07-15 decisions 1 and 2, M07-6 decision 6;
pure: no I/O).

``no_text`` says only that the page gave no text, from the ordinary route and from OCR;
``ocr_unreadable`` says that OCR was needed and did not read it. A page with a page number or a
stamp beside a scan has fewer than ten characters and is read by OCR too.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.extraction.anchors import MAX_PAGE, PageAnchor
from brain.extraction.document import Element, PartFailure
from brain.extraction.document_policy import MAX_PART_FAILURES


def _pages(items: Sequence[Element] | Sequence[PartFailure]) -> set[int]:
    found: set[int] = set()
    for item in items:
        anchor = item.anchor
        assert isinstance(anchor, PageAnchor)
        found.update(range(anchor.first, anchor.last + 1))
    return found


def _first(failure: PartFailure) -> int:
    assert isinstance(failure.anchor, PageAnchor)
    return failure.anchor.first


def with_textless_pages(
    elements: Sequence[Element],
    failures: Sequence[PartFailure],
    pages: int,
    cut_at: int | None,
    *,
    unread: frozenset[int] = frozenset(),
    read: frozenset[int] = frozenset(),
) -> tuple[PartFailure, ...]:
    """``failures`` of a paged document of ``pages`` pages, and one failure for each run of pages
    that lack text for the same reason, in the order of the pages. A page of ``unread`` needed OCR
    and was not read (``ocr_unreadable``, whatever it has). Another page without an element is
    ``no_text`` if it has no failure, or if OCR read it (``read``). ``cut_at`` is the page where
    reading stopped: it and those after it were not looked at."""
    end = min(pages, MAX_PAGE) if cut_at is None else cut_at - 1
    with_elements = _pages(elements)
    with_failures = _pages(failures)
    found = list(failures)
    first = 0
    current: str | None = None
    for page in range(1, end + 2):
        reason: str | None = None
        if page > end:
            pass
        elif page in unread:
            reason = "ocr_unreadable"
        elif page not in with_elements and (page in read or page not in with_failures):
            reason = "no_text"
        if reason != current:
            if current is not None:
                found.append(PartFailure(PageAnchor(first, page - 1), current))
            first, current = page, reason
    found.sort(key=_first)  # stable: failures of one page keep their order
    if len(found) > MAX_PART_FAILURES:
        # The last place is kept for the rest of the document.
        rest = found[MAX_PART_FAILURES - 1].anchor
        found[MAX_PART_FAILURES - 1 :] = [PartFailure(rest, "too_large")]
    return tuple(found)
