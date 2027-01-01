"""Slides of a ``.ppt`` that only the slide master or text outside every slide hid (M07-20): the
recorded answers of Tika 4.3.0 to synthetic decks (``slide_inputs``), pure answers, and the extract
job on a real database for a stored deck of the version before.
"""

from __future__ import annotations

import pytest

from brain.extraction import (
    Document,
    ExtractionResult,
    anchor_text,
    extraction_for,
    load_document,
    tika_blocks_calc,
)
from brain.extraction.document_policy import MAX_ELEMENT_CHARS
from brain.extraction.tika_xhtml import document_of, parse_xhtml
from tests.extraction import slide_inputs as inputs
from tests.extraction.job_support import World
from tests.extraction.tika_support import FakeTika, recorded, xhtml

pytestmark = pytest.mark.anyio

PPT = "application/vnd.ms-powerpoint"


async def tika(body: bytes) -> Document:
    return await document_of(await parse_xhtml(body, PPT))


def lost(document: Document) -> list[tuple[str, str]]:
    return [(anchor_text(f.anchor), f.reason) for f in document.part_failures]


def words(document: Document) -> list[tuple[str, str]]:
    return [(anchor_text(e.anchor), e.text) for e in document.elements]


def counted(document: Document) -> int | None:
    return ExtractionResult("0" * 64, PPT, "tika", "1", document).pages_without_text


def slide(content: str = "", *, master: str = "", after: str = "", notes: str = "") -> str:
    noted = f'<div class="notes"><div class="notes-content">{notes}</div></div>' if notes else ""
    return (
        f'<div class="slide"><div class="slide-master-content">{master}</div>'
        f'<div class="slide-content">{content}</div>{after}{noted}</div>'
    )


def deck(*slides: str, outside: str = "") -> bytes:
    return xhtml(f'<div class="slideShow">{"".join(slides)}{outside}</div>')


# --- the recorded answers (criteria 1 and 2) ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "repeated"), [("ppt_master", inputs.BANNER), ("ppt_footer", inputs.FOOTER)]
)
async def test_the_masters_text_is_found_and_is_not_the_slides_own(
    name: str, repeated: str
) -> None:
    document = await tika(recorded(name))
    assert lost(document) == [("slide=2", "no_text"), ("slide=3", "no_text")]
    assert sorted(words(document)) == sorted(
        [("slide=1", "Cellar stock"), *((f"slide={n}", repeated) for n in (1, 2, 3))]
    )


async def test_the_text_of_a_chart_does_not_hide_the_last_slide() -> None:
    document = await tika(recorded("ppt_chart"))
    assert lost(document) == [("slide=2", "unsupported"), ("slide=2", "no_text")]
    assert words(document) == [("slide=1", "Orchard plan")]
    assert counted(document) == 1  # one slide, so the deck is in the gap report


# --- pure answers (criterion 3) -------------------------------------------------------------------


async def test_a_slide_with_notes_alone_under_a_master_with_text() -> None:
    document = await tika(deck(slide(master="<p>Banner</p>", notes="<p>Ladder</p>")))
    assert lost(document) == [("slide=1", "no_text")]
    assert words(document) == [("slide=1", "Banner"), ("slide=1/notes", "Ladder")]


async def test_an_empty_master_and_the_text_after_the_master() -> None:
    document = await tika(deck(slide(), slide("<p>a</p>"), slide("b", master="<p />")))
    assert lost(document) == [("slide=1", "no_text")]


async def test_every_block_of_the_master_is_the_masters() -> None:
    master = (
        "<ul><li><p>one</p></li></ul>two<div><div>three</div>four</div>"
        "<table><tr><td>five</td></tr></table>six"
    )
    header = '<p class="slide-header">Top</p>'
    footer = '<p class="slide-footer">Foot</p>'
    body = deck(slide(master=header + master, after=footer), slide("<p>own</p>", master=master))
    document = await tika(body)
    assert lost(document) == [("slide=1", "no_text")]
    said = [text for anchor, text in words(document) if anchor == "slide=1"]
    assert said == ["Top", "one", "two", "three", "four", "", "six", "Foot"]


async def test_a_slide_with_a_failure_of_its_own_gets_no_no_text() -> None:
    big = "x" * (MAX_ELEMENT_CHARS + 1)
    own = slide(f"<p>{big}</p>", master="<p>Banner</p>")
    assert lost(await tika(deck(own))) == [("slide=1", "too_large")]
    assert lost(await tika(deck(own, outside="<p>chart</p>"))) == [
        ("slide=1", "too_large"),
        ("slide=1", "unsupported"),
    ]


async def test_a_cut_in_the_master(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tika_blocks_calc, "MAX_ELEMENTS", 1)
    body = deck(slide(), slide("<p>a</p>"), slide(master="<p>Banner</p>"), slide())
    assert lost(await tika(body)) == [("slide=1", "no_text"), ("slide=3", "too_large")]


async def test_a_cut_at_the_notes_of_a_slide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tika_blocks_calc, "MAX_ELEMENTS", 1)
    body = deck(slide("<p>a</p>"), slide(notes="<p>Ladder</p>"))
    assert lost(await tika(body)) == [("slide=2/notes", "too_large")]


# --- a stored deck (criterion 5) ------------------------------------------------------------------

RECORD = (
    "SELECT e.extractor_version, e.pages_without_text, e.id FROM revision_extractions l "
    "JOIN extractions e ON e.id = l.extraction_id"
)


async def test_a_stored_deck_of_the_version_before_is_read_again_once(world: World) -> None:
    fake = FakeTika()
    fake.body = recorded("ppt_master")
    source = await world.source()
    _, revision = await world.add(source, "deck.ppt", b"synthetic deck", media_type=PPT)
    older = fake.adapter()
    older.version = older.version.replace("5/", "4/", 1)
    await world.run(source, older)
    ((version, _, first),) = await world.rows(RECORD)
    assert version.startswith("4/")

    await world.run(source, fake.adapter())
    ((version, pages, second),) = await world.rows(RECORD)
    assert (version, pages) == (fake.adapter().version, 2)
    assert version.startswith("5/")
    assert second != first
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    document = await load_document(world.store, record)
    assert document is not None
    assert lost(document) == [("slide=2", "no_text"), ("slide=3", "no_text")]

    puts = fake.puts()
    await world.run(source, fake.adapter())
    assert fake.puts() == puts
    assert await world.rows(RECORD) == [(version, pages, second)]
