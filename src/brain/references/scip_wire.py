"""A bounded reader of the protocol buffer wire format for a SCIP index (M09-7, spec D11).

Written from the public wire format and the field numbers of the public SCIP schema, with no
library. The input is one ``bytes``; every message is a pair of offsets into it, nothing is
copied until a field is used, and a field that is not listed is stepped over by its length and
never decoded, so nesting depth in a skipped field costs nothing. Anything malformed refuses the
whole index with ``ParseRefused("not_protobuf")``; the text of a refusal holds no input.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import NamedTuple, NoReturn

from brain.references.errors import ParseRefused

MAX_SCIP_BYTES = 67_108_864
MAX_SCIP_DOCUMENTS = 100_000
MAX_SCIP_OCCURRENCES = 10_000_000
MAX_RANGE_VALUES = 5

# Wire types.
VARINT, FIXED64, LEN, FIXED32 = 0, 1, 2, 5
_FIXED_WIDTH = {FIXED64: 8, FIXED32: 4}
_MAX_FIELD = (1 << 29) - 1
# Field numbers of the public SCIP schema (checked against a tagged release, see the work file).
INDEX_DOCUMENTS = 2
DOCUMENT_PATH = 1
DOCUMENT_OCCURRENCES = 2
OCCURRENCE_RANGE = 1
OCCURRENCE_SYMBOL = 2
OCCURRENCE_ROLES = 3

Span = tuple[int, int]
_INDEX: Mapping[int, tuple[int, ...]] = {INDEX_DOCUMENTS: (LEN,)}
_PATH: Mapping[int, tuple[int, ...]] = {DOCUMENT_PATH: (LEN,)}
_OCCURRENCES: Mapping[int, tuple[int, ...]] = {DOCUMENT_OCCURRENCES: (LEN,)}
_OCCURRENCE: Mapping[int, tuple[int, ...]] = {
    OCCURRENCE_RANGE: (LEN, VARINT),
    OCCURRENCE_SYMBOL: (LEN,),
    OCCURRENCE_ROLES: (VARINT,),
}


def refuse(reason: str = "not_protobuf") -> NoReturn:
    raise ParseRefused(reason)


def read_varint(data: bytes, pos: int, end: int) -> tuple[int, int]:
    """The varint at ``pos`` (at most 10 bytes, the tenth at most 1) and the offset after it."""
    value = 0
    for index in range(10):
        if pos >= end:
            refuse()
        byte = data[pos]
        pos += 1
        if index == 9 and byte > 1:
            refuse()
        value |= (byte & 0x7F) << (7 * index)
        if byte < 0x80:
            return value, pos
    refuse()


def walk(
    data: bytes, pos: int, end: int, known: Mapping[int, tuple[int, ...]]
) -> Iterator[tuple[int, int, int, int]]:
    """``(field, wire type, a, b)`` for each field of the message in ``data[pos:end]`` whose
    number is in ``known``: a varint gives its value as ``a``, a length-delimited field the span
    ``a:b`` of its content. A known field with a wire type that is not listed refuses; any other
    field is stepped over."""
    while pos < end:
        tag, pos = read_varint(data, pos, end)
        field, wire = tag >> 3, tag & 7
        if field == 0 or field > _MAX_FIELD:
            refuse()
        allowed = known.get(field)
        if allowed is not None and wire not in allowed:
            refuse()
        if wire == VARINT:
            value, pos = read_varint(data, pos, end)
            if allowed is not None:
                yield field, wire, value, 0
        elif wire == LEN:
            length, pos = read_varint(data, pos, end)
            if length > end - pos:
                refuse()
            if allowed is not None:
                yield field, wire, pos, pos + length
            pos += length
        elif wire in _FIXED_WIDTH:
            pos += _FIXED_WIDTH[wire]
            if pos > end:
                refuse()
        else:
            refuse()  # groups (3, 4) and the unused types (6, 7)


class Occurrence(NamedTuple):
    """``range`` is the raw values (``None`` when there were more than ``MAX_RANGE_VALUES``)."""

    range: tuple[int, ...] | None
    symbol: Span | None
    roles: int


def read_occurrence(data: bytes, start: int, stop: int) -> Occurrence:
    values: list[int] = []
    too_many = False
    symbol: Span | None = None
    roles = 0
    for field, wire, first, last in walk(data, start, stop, _OCCURRENCE):
        if field == OCCURRENCE_SYMBOL:
            symbol = (first, last)
        elif field == OCCURRENCE_ROLES:
            roles = first
        elif too_many:
            continue
        elif wire == VARINT:
            if len(values) >= MAX_RANGE_VALUES:
                too_many = True
            else:
                values.append(first)
        else:
            position = first
            while position < last:
                value, position = read_varint(data, position, last)
                if len(values) >= MAX_RANGE_VALUES:
                    too_many = True
                    break
                values.append(value)
    return Occurrence(None if too_many else tuple(values), symbol, roles)


class IndexReader:
    """Walks one index: counts its documents and occurrences against the bounds, which are read
    from this module when the reader is used."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.documents = 0
        self.occurrences = 0

    def documents_of(self) -> Iterator[tuple[Span | None, Iterator[Occurrence]]]:
        """Each ``Document``: the span of its path (``None`` when absent) and its occurrences."""
        data = self.data
        for _, _, start, stop in walk(data, 0, len(data), _INDEX):
            self.documents += 1
            if self.documents > MAX_SCIP_DOCUMENTS:
                refuse("too_many_elements")
            path: Span | None = None
            for _, _, first, last in walk(data, start, stop, _PATH):
                path = (first, last)
            yield path, self._occurrences(start, stop)

    def _occurrences(self, start: int, stop: int) -> Iterator[Occurrence]:
        data = self.data
        for _, _, first, last in walk(data, start, stop, _OCCURRENCES):
            self.occurrences += 1
            if self.occurrences > MAX_SCIP_OCCURRENCES:
                refuse("too_many_elements")
            yield read_occurrence(data, first, last)
