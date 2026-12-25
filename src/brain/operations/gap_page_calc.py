"""Pages of what the operator's fact routes answer (pure, no I/O; ``docs/work/M13-20.md`` decision
5): how many rows fit, and the page of the gap report, whose rows are the collections of several
sources.

A page has at most the rows that were asked for and at most :data:`MAX_BYTES` of JSON as
``retire_calc.as_json`` writes it, but never no row while one is there. The size is counted before
the page is written, each row with the ``next`` that would follow it, so it is never too small.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, NamedTuple
from uuid import UUID

from brain.operations.gap_calc import Fields
from brain.operations.retire_calc import as_json

MAX_BYTES: Final = 256 * 1024
NONE: Final = "none"
_NAMELESS: Final = len(as_json({"": 0})) - 1
_BETWEEN: Final = len(", ")


class Place(NamedTuple):
    """The last row of a page. ``collection_id`` is None for the items without a collection;
    ``whole`` says that the source had no collection to show."""

    source_id: UUID
    collection_id: UUID | None = None
    whole: bool = False


@dataclass(frozen=True, repr=False)
class SourceRows:
    """One source as the report gives it, without its collections; and these, each with its id
    (None: the items without a collection), in the order of the ids with None first."""

    id: UUID
    head: Fields
    rows: Sequence[tuple[UUID | None, Fields]]

    def __repr__(self) -> str:
        return f"<SourceRows {self.id}>"


def size(value: object) -> int:
    """The bytes of ``value`` in the answer, with what separates it from the next."""
    return len(as_json({"": value})) - _NAMELESS + _BETWEEN


def fitting[T](rows: Sequence[T], *, limit: int, head: int, follows: Callable[[T], object]) -> int:
    """How many of ``rows`` are the page. ``head`` is the size of the rest of the answer without a
    row and without ``next``, which is ``follows`` of the last row."""
    held = head
    for number, row in enumerate(rows[:limit]):
        held += size(row)
        if number and held + size(follows(row)) > MAX_BYTES:
            return number
    return min(len(rows), limit)


def shown(place: Place) -> str:
    """``next`` of the gap report."""
    if place.whole:
        return str(place.source_id)
    return f"{place.source_id}.{place.collection_id or NONE}"


def left(found: SourceRows, after: Place) -> SourceRows:
    """``found`` without the rows up to ``after``, a place in this source. The order says what is
    left, not the row, which may be gone by now."""
    last = after.collection_id
    rows = [
        row for row in found.rows if row[0] is not None and (last is None or row[0] > last)
    ]  # a UUID compares as PostgreSQL orders it
    return SourceRows(found.id, found.head, rows)


@dataclass(repr=False)
class GapPage:
    """The page under way. Sources are added in their order until :attr:`full`."""

    limit: int
    sources: list[Fields] = field(default_factory=list)
    next: Place | None = None
    _rows: int = 0
    _bytes: int = field(default_factory=lambda: len(as_json({"sources": [], "next": ""})))
    _last: Place | None = None

    @property
    def full(self) -> bool:
        """True once a row was left out: nothing more is needed."""
        return self.next is not None

    def add(self, found: SourceRows) -> None:
        """The rows of ``found`` that fit. A source without a collection is one row."""
        given: Fields = {"id": str(found.id), **found.head, "collections": []}
        head = size(given)
        rows: Sequence[tuple[Place, Fields | None]] = [
            (Place(found.id, collection_id), fields) for collection_id, fields in found.rows
        ] or [(Place(found.id, whole=True), None)]
        for place, fields in rows:
            more = head + (0 if fields is None else size(fields))
            if self._last is not None and (
                self._rows == self.limit or self._bytes + more + size(shown(place)) > MAX_BYTES
            ):
                self.next = self._last
                return
            if head:
                self.sources.append(given)
                head = 0
            if fields is not None:
                given["collections"].append(fields)
            self._rows += 1
            self._bytes += more
            self._last = place

    def fields(self) -> dict[str, Any]:
        return {"sources": self.sources, "next": None if self.next is None else shown(self.next)}
