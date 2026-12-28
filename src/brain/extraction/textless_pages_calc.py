"""The pages of a PDF from which no text was read (M07-15 decisions 1 and 2; pure: no I/O).

A scan, a blank page, a white picture and a drawing give the same answer of Tika, so the reason
says only that the page gave no text. A page with a page number or a stamp beside a scan is not
noticed.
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
) -> tuple[PartFailure, ...]:
    """``failures`` of a paged document of ``pages`` pages, and one ``no_text`` for each run of
    pages that has neither an element nor a failure, in the order of the pages. ``cut_at`` is the
    page where reading stopped: it and those after it were not looked at."""
    end = min(pages, MAX_PAGE) if cut_at is None else cut_at - 1
    taken = _pages(elements) | _pages(failures)
    found = list(failures)
    first: int | None = None
    for page in range(1, end + 2):
        if page <= end and page not in taken:
            first = page if first is None else first
        elif first is not None:
            found.append(PartFailure(PageAnchor(first, page - 1), "no_text"))
            first = None
    found.sort(key=_first)  # stable: failures of one page keep their order
    if len(found) > MAX_PART_FAILURES:
        # The last place is kept for the rest of the document.
        rest = found[MAX_PART_FAILURES - 1].anchor
        found[MAX_PART_FAILURES - 1 :] = [PartFailure(rest, "too_large")]
    return tuple(found)
