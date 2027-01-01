"""The slides of a presentation from which no text was read (M07-19 decisions 1 and 2; pure: no
I/O). One rule for both adapters that number slides.

``no_text`` says only that the slide gave no text of its own: a slide with a picture alone and a
blank slide look the same. The speaker notes are not the slide, and the caller leaves out what the
slide master repeats on it (M07-20).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from brain.extraction.anchors import MAX_SLIDE, SlideAnchor
from brain.extraction.document import Element, PartFailure
from brain.extraction.document_policy import MAX_PART_FAILURES


def slides_with_text(elements: Sequence[Element]) -> set[int]:
    """The slides that have an element of their own; no element is blank."""
    found: set[int] = set()
    for element in elements:
        anchor = element.anchor
        assert isinstance(anchor, SlideAnchor)
        if not anchor.notes:
            found.add(anchor.number)
    return found


def _number(failure: PartFailure) -> int:
    assert isinstance(failure.anchor, SlideAnchor)
    return failure.anchor.number


def with_textless_slides(
    filled: set[int],
    failures: Sequence[PartFailure],
    slides: int,
    cut_at: int | None,
    beside: Collection[PartFailure] = frozenset(),
) -> tuple[PartFailure, ...]:
    """``failures`` of a deck of ``slides`` slides, and ``no_text`` for each slide that is not in
    ``filled`` and has no failure of its own (one of its notes is none of its own), in the order of
    the slides. A failure of ``beside`` is of text outside every slide and stands at the slide
    before it: it is not that slide's own. ``cut_at`` is the slide where reading stopped: it and
    those after it were not looked at."""
    end = min(slides, MAX_SLIDE) if cut_at is None else cut_at - 1
    failed = {
        failure.anchor.number
        for failure in failures
        if isinstance(failure.anchor, SlideAnchor)
        and not failure.anchor.notes
        and failure not in beside
    }
    found = list(failures)
    found += (
        PartFailure(SlideAnchor(number, False), "no_text")
        for number in range(1, end + 1)
        if number not in filled and number not in failed
    )
    found.sort(key=_number)  # stable: failures of one slide keep their order
    if len(found) > MAX_PART_FAILURES:
        # The last place is kept for the rest of the deck.
        rest = found[MAX_PART_FAILURES - 1].anchor
        found[MAX_PART_FAILURES - 1 :] = [PartFailure(rest, "too_large")]
    return tuple(found)
