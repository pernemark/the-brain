"""M07-13 criterion 3: a part never stands in for another. Each case is written into the rows or the
store by hand; a read then gives ``result_lost``, or ``None`` for a set of another format, and no
character of a text is in the answer or a log record. Real PostgreSQL; the fake store."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest

from brain.core.content_store import object_key
from brain.extraction import parts_calc
from brain.extraction.anchors import Anchor, PageAnchor, SlideAnchor
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.excerpt_calc import Excerpt, NoExcerpt
from tests.extraction.job_support import World
from tests.extraction.parts_support import Made, make, read, rows, stored

pytestmark = pytest.mark.anyio

CANARY = "PART-CANARY"
PLACES: tuple[Anchor | None, ...] = (None, PageAnchor(1, 3), PageAnchor(9, 9))


def _document(word: str, *, count: int = 3, failures: int = 1) -> Document:
    return Document(
        "paged",
        tuple(
            Element("text", PageAnchor(n, n), None, f"{CANARY} {word} {n}")
            for n in range(1, count + 1)
        ),
        tuple(PartFailure(PageAnchor(9, 9), "unreadable") for _ in range(failures)),
    )


@dataclass
class Sets:
    """Two records with sets of several parts of every kind."""

    world: World
    one: Made
    two: Made

    async def change(self, sql: str, *params: object) -> None:
        await self.world.execute(sql, self.one.record.extraction_id, *params)

    async def hashes(self, made: Made, kind: str) -> list[str]:
        return [row[3] for row in await rows(self.world, made.record) if row[0] == kind]

    async def point(self, kind: str, position: int, part_hash: str) -> None:
        await self.world.execute(
            "UPDATE extraction_parts SET part_hash = %s "
            "WHERE extraction_id = %s AND kind = %s AND position = %s",
            part_hash,
            self.one.record.extraction_id,
            kind,
            position,
        )

    async def rewrite(self, kind: str, position: int, change: Callable[[bytes], bytes]) -> None:
        """Put a changed copy of a part and point its row at it."""
        data = await self.world.store.get((await self.hashes(self.one, kind))[position])
        made = change(data)
        assert made != data
        blob = await self.world.store.put(made, "application/octet-stream")
        await self.point(kind, position, blob.content_hash)


@pytest.fixture(autouse=True)
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", 20)
    monkeypatch.setattr(parts_calc, "MAP_PART_BYTES", 5)
    monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 0)


@pytest.fixture
async def sets(world: World) -> Sets:
    one = await stored(world, _document("alpha", count=3, failures=2))
    two = await stored(world, _document("gamma", count=3, failures=2), source=one.source)
    await make(world, one.source)
    made = Sets(world, one, two)
    for kind in parts_calc.KINDS:
        assert len(await made.hashes(one, kind)) > 1, kind
    return made


async def lost(sets: Sets, caplog: pytest.LogCaptureFixture, *places: Anchor | None) -> None:
    """Every read of the first record that the change can reach says that the result is lost."""
    for anchor in places or PLACES:
        got = await read(sets.world, sets.one.record, anchor)
        assert got == NoExcerpt("result_lost"), (anchor, got)
        assert CANARY not in repr(got)
    assert CANARY not in caplog.text
    for record in caplog.records:
        assert CANARY not in str(record.__dict__)


@pytest.fixture(autouse=True)
def logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)


async def test_a_set_as_it_was_made_is_read(sets: Sets) -> None:
    for anchor in PLACES[:2]:
        got = await read(sets.world, sets.one.record, anchor)
        assert isinstance(got, Excerpt)
        assert CANARY in got.text


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_a_part_of_another_record(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    await sets.point(kind, 0, (await sets.hashes(sets.two, kind))[0])
    await lost(sets, caplog, PageAnchor(1, 3))
    if kind != "elements":
        await lost(sets, caplog, None)


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_a_part_of_another_position(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    await sets.point(kind, 0, (await sets.hashes(sets.one, kind))[1])
    await lost(sets, caplog, PageAnchor(1, 3))


@pytest.mark.parametrize(
    ("kind", "other"), [("text", "elements"), ("elements", "failures"), ("failures", "elements")]
)
async def test_a_part_of_another_kind(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str, other: str
) -> None:
    await sets.point(kind, 0, (await sets.hashes(sets.one, other))[0])
    await lost(sets, caplog, PageAnchor(1, 3))


async def test_the_parts_of_an_older_revision_of_the_same_asset(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    old = await stored(world, _document("alpha"), item="doc")
    new = await stored(world, _document("delta"), source=old.source, item="doc", kind="changed")
    assert old.asset == new.asset
    await make(world, old.source)
    mixed = Sets(world, new, old)
    await mixed.point("text", 0, (await mixed.hashes(old, "text"))[0])
    await lost(mixed, caplog, None, PageAnchor(1, 3))


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_a_part_of_another_layout(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    await sets.rewrite(kind, 0, lambda data: data.replace(b" paged\n", b" lines\n", 1))
    await lost(sets, caplog, PageAnchor(1, 3))


def _field(number: int, value: bytes) -> Callable[[bytes], bytes]:
    """The part with one field of its first line changed."""

    def change(data: bytes) -> bytes:
        line, _, body = data.partition(b"\n")
        fields = line.split(b" ")
        fields[number] = value
        return b" ".join(fields) + b"\n" + body

    return change


@pytest.mark.parametrize(
    ("number", "value"),
    [
        (0, b"other-parts"),
        (1, b"2"),
        (2, b"0" * 64),
        (3, b"failures"),
        (4, b"1"),
        (5, b"99"),
        (6, b"99"),
        (7, b"99"),
        (8, b"sheets"),
        (8, b"nowhere"),
    ],
    ids=[
        "mark",
        "format",
        "result",
        "kind",
        "position",
        "text parts",
        "element parts",
        "failure parts",
        "layout",
        "no layout",
    ],
)
async def test_each_field_of_the_first_line_is_compared(
    sets: Sets, caplog: pytest.LogCaptureFixture, number: int, value: bytes
) -> None:
    """The first text part is read without a change first, so that the layout is known."""
    await sets.rewrite("text", 1 if number == 8 else 0, _field(number, value))
    await lost(sets, caplog, None)


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_a_position_missing_in_the_middle_or_at_the_end(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    last = len(await sets.hashes(sets.one, kind)) - 1
    for position in (0, last):
        ((part_hash,),) = await sets.world.rows(
            "DELETE FROM extraction_parts WHERE extraction_id = %s AND kind = %s "
            "AND position = %s RETURNING part_hash",
            sets.one.record.extraction_id,
            kind,
            position,
        )
        await lost(sets, caplog)
        await sets.change(
            "INSERT INTO extraction_parts VALUES (%s, %s, %s, 1, %s)", kind, position, part_hash
        )


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_all_the_rows_of_a_kind_missing(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    await sets.change("DELETE FROM extraction_parts WHERE extraction_id = %s AND kind = %s", kind)
    await lost(sets, caplog)


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_the_only_part_of_a_kind_missing(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    monkeypatch.setattr(parts_calc, "TEXT_PART_CHARS", 100_000)
    monkeypatch.setattr(parts_calc, "MAP_PART_BYTES", 100_000)
    one = await stored(world, _document("alpha"))
    await make(world, one.source)
    mixed = Sets(world, one, one)
    assert len(await rows(world, one.record)) == 3
    await mixed.change("DELETE FROM extraction_parts WHERE extraction_id = %s AND kind = %s", kind)
    await lost(mixed, caplog)


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_one_part_too_many(sets: Sets, caplog: pytest.LogCaptureFixture, kind: str) -> None:
    held = await sets.hashes(sets.one, kind)
    await sets.change(
        "INSERT INTO extraction_parts VALUES (%s, %s, %s, 1, %s)", kind, len(held), held[-1]
    )
    await lost(sets, caplog)


@pytest.mark.parametrize("kind", parts_calc.KINDS)
async def test_a_blob_with_a_changed_byte(
    sets: Sets, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    part_hash = (await sets.hashes(sets.one, kind))[0]
    data = await sets.world.store.get(part_hash)
    sets.world.store.overwrite(part_hash, data[:-1] + bytes([data[-1] ^ 1]))
    assert hashlib.sha256(data).hexdigest() == part_hash
    await lost(sets, caplog, PageAnchor(1, 3))


async def test_a_blob_that_is_gone(sets: Sets, caplog: pytest.LogCaptureFixture) -> None:
    part_hash = (await sets.hashes(sets.one, "text"))[0]
    del sets.world.store._objects[object_key(part_hash)]
    await lost(sets, caplog, None, PageAnchor(1, 3))


@pytest.mark.parametrize("anchor", PLACES)
async def test_a_set_of_another_format_is_no_set(sets: Sets, anchor: Anchor | None) -> None:
    await sets.change("UPDATE extraction_parts SET format = 2 WHERE extraction_id = %s")
    assert await read(sets.world, sets.one.record, anchor) is None


async def test_a_record_without_parts_and_a_failed_one_have_no_set(world: World) -> None:
    one = await stored(world, _document("alpha"))
    assert await read(world, one.record) is None
    failed = replace(one.record, outcome="failed", extraction_id=None, result_hash=None)
    assert await read(world, failed) is None


async def test_nothing_is_said_to_be_there_or_not_without_a_part_read(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Every ``elements`` row of a record lost, and a place or a start that no text part answers:
    the answer is still that the result is lost, not that nothing stands there."""
    one = await stored(world, _document("alpha", failures=0))
    await make(world, one.source)
    mixed = Sets(world, one, one)
    await mixed.change(
        "DELETE FROM extraction_parts WHERE extraction_id = %s AND kind = 'elements'"
    )
    await lost(mixed, caplog, PageAnchor(1, 1), SlideAnchor(1, False))
    for start in (10_000, 10**9):
        assert await read(world, one.record, start=start) == NoExcerpt("result_lost")


@pytest.mark.parametrize(
    ("anchor", "start"), [(PageAnchor(7, 7), 0), (SlideAnchor(1, False), 0), (None, 10**6)]
)
async def test_nothing_there_has_read_a_part(
    world: World, anchor: Anchor | None, start: int
) -> None:
    """Also for a document without elements and failures, whose only part is one of text."""
    for document in (_document("alpha"), Document("paged", ())):
        one = await stored(world, document)
        await make(world, one.source)
        world.store.gets.clear()
        assert await read(world, one.record, anchor, start=start) == NoExcerpt("nothing_there")
        assert world.store.gets
