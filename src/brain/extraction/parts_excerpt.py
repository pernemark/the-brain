"""The excerpt of a large extraction result from its stored parts (``docs/work/M07-13.md``
decisions 4 and 5). It gives what ``excerpt_at`` gives of the decoded document, without the
document: at most one part of the anchors and one of the text are in memory.

**It decides no access.** The caller takes the record from a revision that ``brain.permissions``
has allowed. Every part says in its first line whose it is, and a part that is not the one asked
for gives no text. Nothing here logs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import partial
from itertools import chain
from typing import Any

import psycopg

from brain.core.content_store import BlobNotFound, ContentIntegrityError
from brain.extraction import parts_calc, parts_store
from brain.extraction.anchors import Anchor
from brain.extraction.document import LAYOUT_ANCHORS, PartFailure
from brain.extraction.excerpt_calc import Excerpt, NoExcerpt, check_range
from brain.extraction.parts_calc import ELEMENTS, FAILURES, KINDS, TEXT, Head
from brain.extraction.parts_place_calc import Place, Slice, failure_of, slices_of
from brain.extraction.records import Blobs, RevisionExtraction
from brain.extraction.slices import OffLoop, off_loop
from brain.extraction.text_calc import JOIN, split_text


class _Lost(Exception):
    """A part is missing, damaged or not the one asked for."""


class _Set:
    """The set of one record, read part by part."""

    def __init__(
        self, store: Blobs, result_hash: str, hashes: dict[str, list[str]], work: OffLoop
    ) -> None:
        self._store = store
        self._result_hash = result_hash
        self._hashes = hashes
        self._work = work
        self._counts = tuple(len(hashes[kind]) for kind in KINDS)
        self.layout: str | None = None  # of the parts read so far
        self._text: tuple[int, str] | None = None  # the text part read last

    def count(self, kind: str) -> int:
        return len(self._hashes[kind])

    def _open(
        self, kind: str, position: int, read: Callable[[str, bytes], Any], data: bytes
    ) -> Any:
        """What ``read`` makes of the content of a part, after its first line is compared with what
        was asked for. It runs in ``work``."""
        found = parts_calc.split_part(data)
        if found is None:
            raise _Lost
        head, body = found
        asked = Head(
            parts_calc.PARTS_FORMAT,
            self._result_hash,
            kind,
            position,
            self._counts,
            self.layout or head.layout,
        )
        if (
            head.format != asked.format
            or head.result_hash != asked.result_hash
            or head.kind != asked.kind
            or head.position != asked.position
            or head.counts != asked.counts
            or head.layout != asked.layout
            or head.layout not in LAYOUT_ANCHORS
        ):
            raise _Lost
        self.layout = head.layout
        try:
            return read(head.layout, body)
        except (ValueError, IndexError):
            raise _Lost from None

    async def part(self, kind: str, position: int, read: Callable[[str, bytes], Any]) -> Any:
        try:
            data = await self._store.get(self._hashes[kind][position])
        except (BlobNotFound, ContentIntegrityError):
            raise _Lost from None
        return await self._work(partial(self._open, kind, position, read), data)

    async def text(self, position: int) -> str:
        """The characters of one text part, loaded once while it is the one asked for."""
        if self._text is None or self._text[0] != position:
            self._text = None  # one part in memory at a time
            if not 0 <= position < self.count(TEXT):
                raise _Lost
            text = await self.part(TEXT, position, lambda _, body: body.decode("utf-8"))
            last = position == self.count(TEXT) - 1
            size = parts_calc.TEXT_PART_CHARS
            if len(text) > size or (not last and len(text) != size):
                raise _Lost  # the offsets of the other parts count on it
            self._text = position, text
        return self._text[1]

    async def work[Given, Made](self, function: Callable[[Given], Made], value: Given) -> Made:
        """Parsing, slicing and cutting run here, off the event loop."""
        made: Made = await self._work(function, value)
        return made

    async def assemble(self, place: Place) -> bytearray:
        """The text of the place that its piece is cut from, the slices of one text part at a
        time, so that no more than one part is in memory."""
        made = bytearray()  # the text so far, without a string for each slice
        slices = slices_of(place, parts_calc.TEXT_PART_CHARS, parts_calc.MAX_PIECE_PARTS)
        take = partial(_take, made, slices, None, "")
        while (wanted := await self.work(take, None)) is not None:
            position = wanted[0]
            assert position is not None
            take = partial(_take, made, slices, position, await self.text(position))
            take = partial(take, first=wanted)
        return made


def _take(
    made: bytearray,
    slices: Iterator[Slice],
    at: int | None,
    text: str,
    _: None,
    *,
    first: Slice | None = None,
) -> Slice | None:
    """Add to ``made`` the slices of the text part ``at``, whose characters are ``text``, and the
    blank lines between them; give the first slice of another part, or ``None`` at the end."""
    for position, low, high in chain(() if first is None else (first,), slices):
        if position is not None and position != at:
            return position, low, high
        made += (JOIN if position is None else text)[low:high].encode("utf-8")
    return None


def _cut(window: str, start: int, limit: int, short: bool) -> tuple[str, int | None]:
    """The piece of a window that begins at ``start`` and holds one character over ``limit`` if the
    text has one, as ``excerpt_calc.piece_of`` cuts it. ``short``: the window was cut before the
    end of the text. The piece then ends at its last white space, as if more of no white space
    followed, so that it is a beginning of the piece of the whole window whatever follows."""
    if short:
        piece = next(split_text(window + "x", min(limit, len(window))))
    else:
        piece = next(split_text(window, limit))
    more = short or len(window) > len(piece)
    return piece, start + len(piece) if more else None


def _cut_made(made: bytearray, start: int, limit: int, short: bool) -> tuple[str, int | None]:
    return _cut(made.decode("utf-8"), start, limit, short)


def _cut_held(held: list[str], start: int, limit: int) -> tuple[str, int | None]:
    return _cut("".join(held)[: limit + 1], start, limit, False)


def _part_of(text: str, low: int, high: int) -> str:
    return text[low:high]


def _failures(layout: str, body: bytes) -> list[PartFailure]:
    names, entries = parts_calc.map_body(body, parts_calc.ENTRY[FAILURES, layout])
    return [failure_of(layout, names, entry) for entry in entries]


async def _whole(found: _Set, start: int, limit: int, most_failures: int) -> Excerpt | NoExcerpt:
    """The piece of the whole document."""
    size = parts_calc.TEXT_PART_CHARS
    first, parts = start // size, found.count(TEXT)
    if first >= parts:
        await found.text(0)  # nothing is said of a set of which no part was read
        return NoExcerpt("nothing_there")
    held: list[str] = []
    for position in range(first, min(parts, (start + limit) // size + 1)):
        low = start - first * size if position == first else 0
        taken = partial(_part_of, low=low, high=low + limit + 1)
        held.append(await found.work(taken, await found.text(position)))
        if position == first and start and not held[0]:
            return NoExcerpt("nothing_there")
    failures: list[PartFailure] = []
    for position in range(found.count(FAILURES)):
        if len(failures) >= most_failures:
            break
        failures += await found.part(FAILURES, position, _failures)
    piece, after = await found.work(partial(_cut_held, start=start, limit=limit), held)
    return Excerpt(piece, None, tuple(failures[:most_failures]), after)


def _scan(place: Place, kind: str, layout: str, body: bytes) -> None:
    names, entries = parts_calc.map_body(body, parts_calc.ENTRY[kind, layout])
    add = place.add_elements if kind == ELEMENTS else place.add_failures
    add(layout, names, entries)


async def _at(
    found: _Set, anchor: Anchor, start: int, limit: int, most_failures: int
) -> Excerpt | NoExcerpt:
    """The piece of the place at ``anchor``."""
    place = Place(anchor, start, limit, most_failures)
    for kind in (ELEMENTS, FAILURES):
        for position in range(found.count(kind)):
            await found.part(kind, position, partial(_scan, place, kind))
    if found.layout is None:
        await found.text(0)  # nothing is said of a set of which no part was read
    if place.nothing():
        return NoExcerpt("nothing_there")
    made = await found.assemble(place)
    cut = partial(_cut_made, start=start, limit=limit, short=place.short)
    piece, after = await found.work(cut, made)
    return Excerpt(piece, place.covered(), tuple(place.failures), after)


async def parts_excerpt_for(
    conn: psycopg.AsyncConnection[Any],
    store: Blobs,
    record: RevisionExtraction,
    anchor: Anchor | None,
    *,
    start: int = 0,
    limit: int,
    max_failures: int,
    work: OffLoop = off_loop,
) -> Excerpt | NoExcerpt | None:
    """The excerpt of ``record`` at ``anchor`` (``None``: the whole document) from the offset
    ``start``, as ``excerpt_at`` gives it of the decoded document, with at most ``max_failures``
    failures. **It decides no access.** A store that cannot be reached raises, as everywhere.

    ``None`` means one thing: this record has no set of the present format, so its caller may read
    the whole result. Where ``excerpt_at`` gives ``None`` this gives ``nothing_there``. That,
    ``result_lost`` (a part is missing, damaged or not the record's) and ``too_large`` (a place in
    a record with over ``MAX_MAP_PARTS`` parts of anchors) are answers: no caller falls back on
    them.

    The one difference from ``excerpt_at``: a piece of a place whose elements lie in more than
    ``MAX_PIECE_PARTS`` text parts ends before the next of them, shorter than ``limit``.

    ``work`` parses each part, takes the slices and cuts the piece, all off the event loop."""
    check_range(start, limit)
    if type(max_failures) is not int or max_failures < 0:
        raise ValueError("max_failures must be an integer from 0")
    if record.extraction_id is None or record.result_hash is None:
        return None
    rows = [
        row
        for row in await parts_store.rows_of(conn, record.extraction_id)
        if row[2] == parts_calc.PARTS_FORMAT
    ]
    if not rows:
        return None
    hashes: dict[str, list[str]] = {kind: [] for kind in KINDS}
    for kind, position, _, part_hash in rows:  # by kind and position
        if position != len(hashes[kind]):
            return NoExcerpt("result_lost")
        hashes[kind].append(part_hash)
    if not hashes[TEXT]:
        return NoExcerpt("result_lost")
    maps = len(hashes[ELEMENTS]) + len(hashes[FAILURES])
    if anchor is not None and maps > parts_calc.MAX_MAP_PARTS:
        return NoExcerpt("too_large")
    found = _Set(store, record.result_hash, hashes, work)
    try:
        if anchor is None:
            return await _whole(found, start, limit, max_failures)
        return await _at(found, anchor, start, limit, max_failures)
    except _Lost:
        return NoExcerpt("result_lost")
