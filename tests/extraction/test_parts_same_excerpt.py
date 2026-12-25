"""M07-13 criterion 1: what the parts give is what ``excerpt_at`` gives of the decoded document.
Generated documents of every layout and element kind, from a fixed seed, with the sizes of the
parts lowered so that cuts fall everywhere. Real PostgreSQL; the fake store, which keeps the same
ledger. All content is synthetic."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from brain.core.content_store import BlobRef, blob_ref, object_key
from brain.extraction import parts_calc
from brain.extraction.anchors import (
    Anchor,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.document_policy import PART_FAILURE_REASONS
from brain.extraction.excerpt_calc import Excerpt, NoExcerpt, _elements_at, _failures_at, excerpt_at
from brain.extraction.parts_excerpt import parts_excerpt_for
from brain.extraction.parts_job import PARTS_MEDIA_TYPE
from brain.extraction.text_calc import element_text
from tests.extraction.job_support import CountingStore, World
from tests.extraction.parts_support import Made, make, stored

pytestmark = pytest.mark.anyio

SIZE = 7  # characters of a text part
MAP = 120  # bytes at which a part of anchors ends
TRIPLES = 20_000
DOCUMENTS = 100
AT_LEAST = 100
WIDE = "\U0001f333"


def _words(chance: random.Random) -> str:
    letters = ["a", "b", "c", "d", " ", " ", "\n", "\u00e5", "\u6f22", WIDE]
    made = "".join(chance.choice(letters) for _ in range(chance.choice((1, 2, 4, 9, 20, 40))))
    return made if made.strip() else made + "x"


def _rows(chance: random.Random) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(_words(chance) for _ in range(chance.randint(1, 3)))
        for _ in range(chance.randint(1, 3))
    )


def _anchor(chance: random.Random, layout: str) -> Anchor:
    """An anchor of the layout, among few enough places that they are met again."""
    first = chance.randint(1, 9)
    last = first + chance.choice((0, 0, 0, 1, 3))
    if layout == "paged":
        return PageAnchor(first, last)
    if layout == "lines":
        return LineAnchor(first, last)
    if layout == "slides":
        return SlideAnchor(first, chance.random() < 0.3)
    if layout == "sections":
        if chance.random() < 0.05:
            return SectionAnchor((0,))
        return SectionAnchor(tuple(chance.randint(1, 3) for _ in range(chance.randint(1, 3))))
    column = chance.randint(1, 4)
    sheet = chance.choice(("S", "Sales Q1", "\u6f22 b"))
    return SheetAnchor(sheet, first, column, last, column + chance.choice((0, 0, 2)))


def _element(chance: random.Random, layout: str, anchor: Anchor) -> Element:
    if layout == "sheets":
        return Element("sheet", anchor, None, "", rows=_rows(chance))
    section = anchor if isinstance(anchor, SectionAnchor) and anchor.path != (0,) else None
    if isinstance(anchor, SlideAnchor) and anchor.notes:
        return Element("notes", anchor, section, _words(chance))
    kind = chance.choice(("text", "text", "table", "heading"))
    if kind == "table":
        return Element(kind, anchor, section, chance.choice(("", "cap")), None, _rows(chance))
    if kind == "heading" and anchor != SectionAnchor((0,)):
        return Element(kind, anchor, section, _words(chance), 1)
    return Element("text", anchor, section, _words(chance))


def _document(chance: random.Random, layout: str, count: int, failures: int) -> Document:
    anchors = [_anchor(chance, layout) for _ in range(count)]
    # Text before the first heading comes before it.
    anchors.sort(key=lambda anchor: anchor != SectionAnchor((0,)))
    return Document(
        layout,
        tuple(_element(chance, layout, anchor) for anchor in anchors),
        tuple(
            PartFailure(_anchor(chance, layout), chance.choice(PART_FAILURE_REASONS))
            for _ in range(failures)
        ),
    )


def _documents(chance: random.Random) -> list[Document]:
    layouts = ("paged", "slides", "sections", "lines", "sheets")
    made = []
    for number in range(DOCUMENTS):
        count = (0, 3, 8, 20, 40, 60)[number % 6] if number % 25 else 0
        failures = (0, 1, 2, 5, 12)[number % 5]
        made.append(_document(chance, layouts[number % 5], count, failures))
    return made


def _places(chance: random.Random, document: Document) -> list[Anchor | None]:
    found = [element.anchor for element in document.elements]
    found += [failure.anchor for failure in document.part_failures]
    ranges: list[Anchor] = []
    if document.layout == "paged":
        ranges = [PageAnchor(1, 100), PageAnchor(3, 6)]
    elif document.layout == "lines":
        ranges = [LineAnchor(1, 100), LineAnchor(3, 6)]
    elif document.layout == "sheets":
        ranges = [SheetAnchor(name, 1, 1, 100, 100) for name in ("S", "Sales Q1", "\u6f22 b")]
        ranges += [SheetAnchor("S", 1, 2, 100, 2), SheetAnchor("none", 1, 1, 1, 1)]
    elif document.layout == "sections":
        ranges = [SectionAnchor((1,)), SectionAnchor((2,)), SectionAnchor((3,))]
    others: list[Anchor] = [_anchor(chance, document.layout) for _ in range(5)]
    others.append(SlideAnchor(1, False) if document.layout != "slides" else PageAnchor(1, 1))
    return [None, *ranges, *ranges, *chance.sample(found, min(len(found), 8)), *others]


@dataclass(frozen=True)
class _Truth:
    """What the test works out of the decoded document for one place, once."""

    here: list[int]  # the numbers of its elements
    failures: int
    length: int  # characters of its text
    # For each of them its offset in the document's text, or ``None`` for a blank line that is not
    # there.
    sources: list[int | None]


def _truth(document: Document, anchor: Anchor | None) -> _Truth:
    offsets, at = [], 0
    for element in document.elements:
        offsets.append(at)
        at += len(element_text(element)) + 2
    wanted = {id(element) for element in _elements_at(document, anchor)}
    here = [n for n, element in enumerate(document.elements) if id(element) in wanted]
    sources: list[int | None] = []
    before: int | None = None
    for number in here:
        length = len(element_text(document.elements[number]))
        if before is not None:
            joined = number == before + 1
            sources += [offsets[number] - 2, offsets[number] - 1] if joined else [None, None]
        sources += range(offsets[number], offsets[number] + length)
        before = number
    return _Truth(here, len(_failures_at(document, anchor)), len(sources), sources)


class _Text:
    """The text of the whole document, and where its blank lines and table rows are."""

    def __init__(self, document: Document) -> None:
        self.text = "\n\n".join(element_text(element) for element in document.elements)
        self.rows: set[int] = set()
        self.joins: set[int] = set()
        at = 0
        for element in document.elements:
            made = element_text(element)
            if element.rows is not None:
                self.rows.update(range(at + 1, at + len(made)))
            self.joins.update(range(at + len(made), at + len(made) + 3))
            at += len(made) + 2

    def cuts(self, sources: list[int | None]) -> set[str]:
        """The kinds of the cuts between two text parts that fall inside a piece."""
        inside = set(sources)
        kinds = set()
        for cut in (s for s in sources if s is not None and s % SIZE == 0 and s - 1 in inside):
            if self.text[cut - 1].isalnum() and self.text[cut].isalnum():
                kinds.add("a cut in a word")
            if cut in self.joins and "\n" in self.text[cut - 1 : cut + 1]:
                kinds.add("a cut in the blank line")
            if cut in self.rows:
                kinds.add("a cut in a table row")
            if WIDE in self.text[cut - 1 : cut + 1]:
                kinds.add("a cut beside a wide character")
        return kinds


def _count(
    seen: Counter[str],
    text: _Text,
    truth: _Truth,
    anchor: Anchor | None,
    start: int,
    want: Excerpt | None,
) -> None:
    if not text.text:
        seen["a document without elements"] += 1
    if anchor is not None and truth.failures and not truth.here:
        seen["a place with failures alone"] += 1
    if start and start < truth.length:
        seen["start before the end"] += 1
    if start and start == truth.length:
        seen["start at the end"] += 1
    if start > truth.length:
        seen["start past the end"] += 1
    if want is None or not want.text:
        return
    here = truth.here
    if anchor is not None and here and here[-1] - here[0] >= len(here):
        seen["a range of elements that lie apart"] += 1
    seen.update(text.cuts(truth.sources[start : start + len(want.text)]))


CASES = (
    "a cut in a word",
    "a cut in the blank line",
    "a cut in a table row",
    "a cut beside a wide character",
    "a range of elements that lie apart",
    "a place with failures alone",
    "more failures than are asked for",
    "start before the end",
    "start at the end",
    "start past the end",
    "a document without elements",
    "a piece that would need a ninth part",
)


@pytest.fixture
def sizes(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    def lower() -> None:
        monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", SIZE)
        monkeypatch.setattr(parts_calc, "MAP_PART_BYTES", MAP)
        monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 0)

    lower()
    return lower


class _Unledgered(CountingStore):
    """Keeps the parts without their ledger rows: each row costs two connections, the documents
    have thousands of parts at these sizes, and no read asks the ledger."""

    async def put(self, data: bytes, media_type: str) -> BlobRef:
        if media_type != PARTS_MEDIA_TYPE:
            return await super().put(data, media_type)
        ref = blob_ref(data, media_type)
        await self._write(object_key(ref.content_hash), data)
        return ref


async def _made(world: World, documents: list[Document]) -> list[Made]:
    world.store = _Unledgered(world.connect)
    source = await world.source()
    made = [await stored(world, document, source=source) for document in documents]
    await make(world, source)
    return made


async def _inline(work: Callable[[Any], Any], value: Any) -> Any:
    return work(value)


async def test_20_000_reads_give_what_the_decoded_document_gives(
    world: World, sizes: Callable[[], None]
) -> None:
    chance = random.Random(613)
    made = await _made(world, _documents(chance))
    seen: Counter[str] = Counter()
    async with world.connect() as conn:

        async def parts(one: Made, anchor: Anchor | None, start: int, limit: int, most: int) -> Any:
            return await parts_excerpt_for(
                conn,
                world.store,
                one.record,
                anchor,
                start=start,
                limit=limit,
                max_failures=most,
                work=_inline,
            )

        for one in made:
            document = one.document
            assert document is not None
            places = _places(chance, document)
            text = _Text(document)
            truths = {anchor: _truth(document, anchor) for anchor in places}
            for _ in range(TRIPLES // DOCUMENTS):
                anchor = chance.choice(places)
                truth = truths[anchor]
                length = truth.length
                start = chance.choice((0, 0, length, length + 1, chance.randint(0, length + 3)))
                limit = chance.choice((1, 2, 3, 8, 13, 50, 60, 200, 1000))
                most = chance.choice((0, 1, 100, 100))
                want = excerpt_at(document, anchor, start=start, limit=limit)
                got = await parts(one, anchor, start, limit, most)
                _count(seen, text, truth, anchor, start, want)
                if want is None:
                    assert got == NoExcerpt("nothing_there"), (document, anchor, start, limit)
                    continue
                assert isinstance(got, Excerpt), (document, anchor, start, limit, got)
                if len(want.failures) > most:
                    seen["more failures than are asked for"] += 1
                assert (got.anchor, got.failures) == (want.anchor, want.failures[:most])
                # The text parts that the piece and the character after it lie in.
                needed = {
                    source // SIZE
                    for source in truth.sources[start : start + limit + 1]
                    if source is not None
                }
                if anchor is not None and len(needed) > parts_calc.MAX_PIECE_PARTS:
                    seen["a piece that would need a ninth part"] += 1
                    assert got.text
                    assert want.text.startswith(got.text), (anchor, start, limit)
                    assert got.next == start + len(got.text)
                else:
                    assert (got.text, got.next) == (want.text, want.next), (anchor, start, limit)
            for anchor in places[:4]:
                await _joined(document, anchor, chance.choice((5, 40, 90)), parts, one)
    assert {case: seen[case] >= AT_LEAST for case in CASES} == dict.fromkeys(CASES, True), seen


async def _joined(
    document: Document, anchor: Anchor | None, limit: int, parts: Any, one: Made
) -> None:
    """The pieces that ``next`` leads through are the whole text of the place."""
    want = excerpt_at(document, anchor, limit=10**9)
    if want is None:
        return
    held: list[str] = []
    start: int | None = 0
    while start is not None:
        got = await parts(one, anchor, start, limit, 0)
        assert isinstance(got, Excerpt), (anchor, start, got)
        assert got.next is None or got.next == start + len(got.text) > start
        held.append(got.text)
        start = got.next
    assert "".join(held) == want.text
