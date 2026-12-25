"""What stands at an anchor, gathered from the entries of the parts, and which characters of which
text parts make its piece (``docs/work/M07-13.md`` decision 5; pure: no I/O). The rules of what
stands where are those of ``excerpt_calc``, on numbers instead of anchors.

A *place* has a text of its own, the texts of its elements joined by a blank line. Only the elements
that the asked piece touches are kept, neighbours in the document as one span of its text, so that a
place of a great many elements costs no more memory than its piece.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from brain.core.exact_types import is_exactly
from brain.extraction.anchors import (
    Anchor,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document import LAYOUT_ANCHORS, PartFailure
from brain.extraction.document_policy import PART_FAILURE_REASONS
from brain.extraction.parts_calc import anchor_of
from brain.extraction.text_calc import JOIN

Numbers = tuple[int, ...]
# A slice of a text part (its position, from, to), or of the blank line (None, from, to).
Slice = tuple[int | None, int, int]


def _matcher(layout: str, asked: Anchor, names: list[str]) -> Callable[[Numbers], bool]:
    """Whether the anchor of an entry stands at ``asked``, an anchor of the layout's class."""
    if isinstance(asked, PageAnchor | LineAnchor):
        first, last = asked.first, asked.last
        return lambda found: found[0] <= last and found[1] >= first
    if isinstance(asked, SlideAnchor):
        wanted = (asked.number, int(asked.notes))
        return lambda found: found[:2] == wanted
    if isinstance(asked, SectionAnchor):
        path, depth = asked.path, len(asked.path)
        return lambda found: found[0] >= depth and found[1 : 1 + depth] == path
    assert isinstance(asked, SheetAnchor)
    if asked.sheet not in names:
        return lambda found: False
    number = names.index(asked.sheet)
    top, left, bottom, right = (
        asked.first_row,
        asked.first_column,
        asked.last_row,
        asked.last_column,
    )
    return lambda found: (
        found[0] == number
        and found[1] <= bottom
        and found[3] >= top
        and found[2] <= right
        and found[4] >= left
    )


class _Cover:
    """The smallest range or rectangle around the anchors added; other anchors cover themselves."""

    def __init__(self) -> None:
        self.low: list[int] = []
        self.high: list[int] = []

    def add(self, asked: Anchor, found: Numbers) -> None:
        if isinstance(asked, PageAnchor | LineAnchor):
            low, high = found[:1], found[1:2]
        elif isinstance(asked, SheetAnchor):
            low, high = found[1:3], found[3:5]
        else:
            return
        if not self.low:
            self.low, self.high = list(low), list(high)
            return
        for index, number in enumerate(low):
            if number < self.low[index]:
                self.low[index] = number
        for index, number in enumerate(high):
            if number > self.high[index]:
                self.high[index] = number

    def anchor(self, asked: Anchor) -> Anchor:
        if isinstance(asked, PageAnchor | LineAnchor):
            return type(asked)(self.low[0], self.high[0])
        if isinstance(asked, SheetAnchor):
            return SheetAnchor(asked.sheet, *self.low, *self.high)
        return asked


@dataclass
class Place:
    """What stands at ``asked``, taken from the parts in their order."""

    asked: Anchor
    start: int
    limit: int
    most_failures: int
    matched: int = 0  # elements
    length: int = 0  # characters of the text of the place
    kept_from: int = 0  # where the kept text begins in it
    lead: bool = False  # whether the kept text begins with a blank line
    # Pairs of offsets, [from, to) of the document's text: numbers alone, however many there are.
    spans: array[int] = field(default_factory=lambda: array("I"))
    short: bool = False  # whether :func:`slices_of` stopped before a text part over the bound
    failures: list[PartFailure] = field(default_factory=list)
    failed: bool = False  # whether a failure stands here
    _elements: _Cover = field(default_factory=_Cover)
    _missing: _Cover = field(default_factory=_Cover)

    def _here(self, layout: str, names: list[str]) -> Callable[[Numbers], bool]:
        if not is_exactly(self.asked, LAYOUT_ANCHORS[layout]):
            return lambda found: False
        return _matcher(layout, self.asked, names)

    def add_elements(self, layout: str, names: list[str], entries: Iterable[Numbers]) -> None:
        here = self._here(layout, names)
        beyond = self.start + self.limit + 1
        cover = self._elements.add
        asked, spans, join = self.asked, self.spans, len(JOIN)
        for entry in entries:
            if not here(entry):
                continue
            offset, length = entry[-2], entry[-1]
            begin = self.length
            end = begin + (join if self.matched else 0) + length
            self.matched += 1
            self.length = end
            cover(asked, entry)
            if end <= self.start or begin >= beyond:
                continue
            if not spans:
                self.kept_from, self.lead = begin, self.matched > 1
            elif offset == spans[-1] + join:
                spans[-1] = offset + length
                continue
            spans.append(offset)
            spans.append(offset + length)

    def add_failures(self, layout: str, names: list[str], entries: Iterable[Numbers]) -> None:
        here = self._here(layout, names)
        for entry in entries:
            if not here(entry):
                continue
            self.failed = True
            self._missing.add(self.asked, entry)
            if len(self.failures) < self.most_failures:
                self.failures.append(failure_of(layout, names, entry))

    def nothing(self) -> bool:
        """Nothing stands at the place, or ``start`` is past the end of its text."""
        if not self.matched and not self.failed:
            return True
        return bool(self.start) and self.start >= self.length

    def covered(self) -> Anchor:
        return (self._elements if self.matched else self._missing).anchor(self.asked)


def failure_of(layout: str, names: list[str], entry: Numbers) -> PartFailure:
    """The part failure that an entry of a ``failures`` part stands for."""
    return PartFailure(anchor_of(layout, names, entry), PART_FAILURE_REASONS[entry[-1]])


def _kept(place: Place) -> Iterator[tuple[int | None, int]]:
    """The kept text in its order: (offset in the document's text, length), or (None, 2) for a
    blank line that is not taken from it."""
    for number in range(0, len(place.spans), 2):
        if number or place.lead:
            yield None, len(JOIN)
        first = place.spans[number]
        yield first, place.spans[number + 1] - first


def slices_of(place: Place, size: int, most_parts: int) -> Iterator[Slice]:
    """The slices that make the text of the place from ``start`` on, one character more than
    ``limit`` if there is one, out of text parts of ``size`` characters. They end before a part
    over ``most_parts``, and ``place.short`` says so."""
    skip = place.start - place.kept_from
    end = skip + place.limit + 1
    parts: set[int] = set()
    at = 0
    for offset, length in _kept(place):
        low, high = max(skip - at, 0), min(end - at, length)
        at += length
        if low >= high:
            continue
        if offset is None:
            yield None, low, high
            continue
        first, last = offset + low, offset + high
        while first < last:
            part = first // size
            if part not in parts and len(parts) == most_parts:
                place.short = True
                return
            parts.add(part)
            upto = min(last, (part + 1) * size)
            yield part, first - part * size, upto - part * size
            first = upto
