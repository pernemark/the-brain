"""The second stored form of a large extraction result: parts from which the text at an anchor, or a
piece of the whole, is read without the document (``docs/work/M07-13.md`` decisions 1 and 4; pure:
no I/O).

A part is one blob: a first line, then its content. The line says whose the part is: the format,
the ``result_hash`` of its record, its kind and position, how many parts of each kind the set has,
and the layout of the document. There are three kinds:

- ``text``: the text of the whole document, its elements joined as an excerpt joins them, cut every
  ``TEXT_PART_CHARS`` characters, as UTF-8;
- ``elements``: for each element, in order, its anchor as numbers, the offset of its text and its
  length;
- ``failures``: for each part of the document that could not be read, its anchor in the same way and
  the number of its reason.

A part of the last two kinds begins with a line of three numbers (sheet names, their bytes,
entries), then the names of the sheets its entries use, one a line, then the entries; it ends with
the entry at which names and entries reach ``MAP_PART_BYTES``. An anchor of a sheet has the number
of its name among those of its part. The same result gives the same bytes every time.

**A change of the sizes, of an entry or of the order of ``PART_FAILURE_REASONS`` other than by
adding one is a new ``PARTS_FORMAT``.** Before the second one, see ``parts_store.write`` on the
purge.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Final

from brain.extraction.anchors import (
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document import Document
from brain.extraction.document_policy import PART_FAILURE_REASONS
from brain.extraction.text_calc import JOIN, element_text

PARTS_FORMAT: Final = 1
TEXT_PART_CHARS = 100_000
MAP_PART_BYTES = 256 * 1024
# A record has parts when its stored result is over the first and at most the second, by the ledger.
PARTS_FROM_BYTES = 1024 * 1024
PARTS_TO_BYTES = 24 * 1024 * 1024
MAX_PIECE_PARTS = 8  # text parts that a piece of a place loads
MAX_MAP_PARTS = 64  # parts of `elements` and `failures` that a place loads

TEXT: Final = "text"
ELEMENTS: Final = "elements"
FAILURES: Final = "failures"
KINDS: Final = (TEXT, ELEMENTS, FAILURES)
_MAGIC: Final = b"brain-parts"

# The numbers of an anchor, by layout: pages and lines first and last; a slide and whether its
# notes; a section the length of its path and six ordinals; a sheet range name, rows and columns.
_ANCHOR: Final = {
    "paged": "<II",
    "slides": "<IB",
    "sections": "<B6I",
    "lines": "<II",
    "sheets": "<IIHIH",
}
ENTRY: Final = {
    (ELEMENTS, layout): struct.Struct(anchor + "II") for layout, anchor in _ANCHOR.items()
} | {(FAILURES, layout): struct.Struct(anchor + "B") for layout, anchor in _ANCHOR.items()}
_Anchor = PageAnchor | SlideAnchor | SectionAnchor | LineAnchor | SheetAnchor


@dataclass(frozen=True, slots=True, repr=False)
class Part:
    """One blob of a set."""

    kind: str
    position: int
    data: bytes


@dataclass(frozen=True, slots=True, repr=False)
class Head:
    """The first line of a part. ``counts`` are the set's parts of each of ``KINDS``."""

    format: int
    result_hash: str
    kind: str
    position: int
    counts: tuple[int, ...]
    layout: str


def head_line(head: Head) -> bytes:
    numbers = " ".join(str(count) for count in head.counts)
    return (
        f"{_MAGIC.decode()} {head.format} {head.result_hash} {head.kind} {head.position} "
        f"{numbers} {head.layout}\n"
    ).encode("ascii")


def split_part(data: bytes) -> tuple[Head, bytes] | None:
    """The first line of ``data`` and what follows it; ``None`` if it has no such line."""
    end = data.find(b"\n")
    fields = data[: max(end, 0)].split(b" ")
    if len(fields) != 9 or fields[0] != _MAGIC:
        return None
    try:
        _, made, result_hash, kind, position, *counts, layout = (f.decode("ascii") for f in fields)
        head = Head(
            int(made),
            result_hash,
            kind,
            int(position),
            tuple(int(count) for count in counts),
            layout,
        )
    except ValueError:
        return None
    return head, data[end + 1 :]


def _numbers(anchor: _Anchor, names: dict[str, int]) -> tuple[int, ...]:
    if isinstance(anchor, PageAnchor | LineAnchor):
        return anchor.first, anchor.last
    if isinstance(anchor, SlideAnchor):
        return anchor.number, anchor.notes
    if isinstance(anchor, SectionAnchor):
        return (len(anchor.path), *anchor.path, *(0,) * (6 - len(anchor.path)))
    number = names.setdefault(anchor.sheet, len(names))
    return number, anchor.first_row, anchor.first_column, anchor.last_row, anchor.last_column


def _map_bodies(
    entry: struct.Struct, items: Iterable[tuple[_Anchor, tuple[int, ...]]]
) -> Iterator[bytes]:
    names: dict[str, int] = {}
    packed = bytearray()
    named = 0  # bytes of the names

    def body() -> bytes:
        head = "\n".join(names).encode("utf-8")
        return b"%d %d %d\n" % (len(names), len(head), len(packed) // entry.size) + head + packed

    for anchor, rest in items:
        known = len(names)
        packed += entry.pack(*_numbers(anchor, names), *rest)
        if len(names) > known and isinstance(anchor, SheetAnchor):
            named += len(anchor.sheet.encode("utf-8")) + 1
        if len(packed) + named >= MAP_PART_BYTES:
            yield body()
            names.clear()
            packed.clear()
            named = 0
    if packed:
        yield body()


def map_body(body: bytes, entry: struct.Struct) -> tuple[list[str], Iterator[tuple[int, ...]]]:
    """The sheet names and the entries of what follows the first line of a map part;
    ``ValueError`` if it is not one."""
    end = body.index(b"\n")
    count, size, entries = (int(number) for number in body[:end].split(b" "))
    names = body[end + 1 : end + 1 + size].decode("utf-8").split("\n") if count else []
    packed = memoryview(body)[end + 1 + size :]
    if len(names) != count or len(packed) != entries * entry.size:
        raise ValueError("not a map part")
    return names, entry.iter_unpack(packed)


class _Cut:
    """Text given piece by piece, as parts of ``TEXT_PART_CHARS`` characters."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self._held: list[str] = []
        self._length = 0

    def add(self, text: str) -> None:
        at = 0
        while at < len(text):
            piece = text[at : at + TEXT_PART_CHARS - self._length]
            self._held.append(piece)
            self._length += len(piece)
            at += len(piece)
            if self._length == TEXT_PART_CHARS:
                self.close()

    def close(self) -> None:
        self.parts.append("".join(self._held).encode("utf-8"))
        self._held, self._length = [], 0

    def done(self) -> list[bytes]:
        if self._length or not self.parts:  # a document without text has one empty part
            self.close()
        return self.parts


def parts_of(document: Document, result_hash: str) -> list[Part]:
    """The parts of the document of the result ``result_hash``."""
    text = _Cut()
    spans: list[tuple[_Anchor, tuple[int, ...]]] = []
    offset = 0
    for element in document.elements:
        if spans:
            text.add(JOIN)
            offset += len(JOIN)
        made = element_text(element)
        text.add(made)
        spans.append((element.anchor, (offset, len(made))))
        offset += len(made)
    layout = document.layout
    failures = (
        (failure.anchor, (PART_FAILURE_REASONS.index(failure.reason),))
        for failure in document.part_failures
    )
    bodies = {
        TEXT: text.done(),
        ELEMENTS: list(_map_bodies(ENTRY[ELEMENTS, layout], spans)),
        FAILURES: list(_map_bodies(ENTRY[FAILURES, layout], failures)),
    }
    counts = tuple(len(bodies[kind]) for kind in KINDS)
    made_parts: list[Part] = []
    for kind in KINDS:
        for position, body in enumerate(bodies[kind]):
            head = Head(PARTS_FORMAT, result_hash, kind, position, counts, layout)
            made_parts.append(Part(kind, position, head_line(head) + body))
    return made_parts


def anchor_of(layout: str, names: list[str], numbers: tuple[int, ...]) -> _Anchor:
    """The anchor that an entry's numbers stand for."""
    if layout == "paged":
        return PageAnchor(numbers[0], numbers[1])
    if layout == "lines":
        return LineAnchor(numbers[0], numbers[1])
    if layout == "slides":
        return SlideAnchor(numbers[0], bool(numbers[1]))
    if layout == "sections":
        return SectionAnchor(numbers[1 : 1 + numbers[0]])
    return SheetAnchor(names[numbers[0]], *numbers[1:5])
