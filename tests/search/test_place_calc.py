"""Which place of a chunk a passage shows and cites (M08-21 criteria 3 to 6). Pure; every text is
invented."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from brain.extraction.anchor_calc import anchor_text, parse_anchor
from brain.extraction.anchors import LineAnchor, PageAnchor, SectionAnchor, SlideAnchor
from brain.extraction.document import Document, Element
from brain.extraction.excerpt_calc import stands_at
from brain.extraction.text_calc import element_text
from brain.search import combined_search
from brain.search.chunks_calc import CHUNK_CHARS, MAX_ANCHORS, MAX_CHUNKS, Chunk, chunk_document
from brain.search.place_calc import places, shown
from brain.search.search_errors import IndexRejected
from brain.search.snippet_calc import SNIPPET_CHARS, query_words

QUESTION = "What is the yield of the quince?"
PLAN = "Orchard plan. What the plan is about, and how it came to be"
COUNT = "Harvest count. Quince yield: seven baskets"


def slide(number: int, text: str, notes: bool = False) -> Element:
    """A slide's text; a blank one is a table whose one cell is blank."""
    if not text.strip():
        return Element("table", SlideAnchor(number, notes), None, "", rows=((text,),))
    return Element("notes" if notes else "text", SlideAnchor(number, notes), None, text)


def deck(*texts: str) -> Document:
    return Document("slides", tuple(slide(n, text) for n, text in enumerate(texts, start=1)))


def chunks(document: Document, limit: int = CHUNK_CHARS) -> tuple[Chunk, ...]:
    found, cut = chunk_document(document, limit=limit, max_chunks=MAX_CHUNKS)
    assert not cut
    return found


def passage(document: Document, query: str) -> tuple[str, str]:
    """The anchor and snippet for the one chunk of ``document``."""
    (chunk,) = chunks(document)
    found = shown(chunk.anchors, chunk.body, list(chunk.starts), query)
    assert found is not None
    (anchor,), cut = found
    if cut.strip():
        assert stands_at(document, parse_anchor(anchor), cut)
    return anchor, cut


# --- criterion 3: the choice ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("texts", "query", "anchor", "cut"),
    [
        ((PLAN, "Cellar rules", COUNT), QUESTION, "slide=3", COUNT),
        (("Cellar rules", "Keep pears cool"), "pears?", "slide=2", "Keep pears cool"),
        (("Cellar rules", "Keep pears cool"), "«(PEARS)»!", "slide=2", "Keep pears cool"),
        (("a", "a quince", "b", "a quince"), "quince", "slide=2", "a quince"),
        (("first words", "second words"), "?! ... ++", "slide=1", "first words"),
        (("first words", "second words"), "unheard", "slide=1", "first words"),
        ((" ", "\n", "first words", "second words"), "unheard", "slide=3", "first words"),
        ((" ", "first words"), "?!", "slide=2", "first words"),
        ((" ", "  "), "unheard", "slide=1", " "),
        # A word in many places counts for less than a shorter one in a single place.
        (("harvest",) * 4 + ("figs",), "harvest figs", "slide=5", "figs"),
        # A word as it was written stands in the later place alone (M12-126).
        (("int c;", "Build it with C++"), "C++?", "slide=2", "Build it with C++"),
        (("a c note", "Written in C#"), "(C#)", "slide=2", "Written in C#"),
        (("net of pears", "The .NET build"), ".NET.", "slide=2", "The .NET build"),
        # The written form absent: the first place with the bare word.
        (("int c;", "a c note"), "C++", "slide=1", "int c;"),
        # Both close together.
        (("int c; C++", "C++"), "C++", "slide=1", "int c; C++"),
        # An equal sum: the first place.
        (("plum", "pear"), "pear plum", "slide=1", "plum"),
    ],
)
def test_the_choice(texts: tuple[str, ...], query: str, anchor: str, cut: str) -> None:
    assert passage(deck(*texts), query) == (anchor, cut)


def test_the_snippet_is_the_window_of_the_rarest_word_and_the_first_one_on_a_tie() -> None:
    lead = "w" * 150 + " "
    text = lead + "is " + "x" * 200 + " quince " + "y" * 200 + " medlar"
    for query, word in (
        ("is quince", "quince"),
        ("quince medlar", "quince"),
        ("medlar quince", "quince"),
    ):
        _, cut = passage(deck(text), query)
        assert cut.index(word) == 100


def test_the_words_of_the_query() -> None:
    assert query_words(QUESTION) == ["What", "is", "the", "yield", "of", "quince"]
    assert query_words("(a-b) ?? c++ A-B") == ["a-b", "c", "c++"]
    assert query_words(" ".join(f"t{n:02}" for n in range(40))) == [f"t{n:02}" for n in range(32)]


# --- criterion 4: the edges -----------------------------------------------------------------------


def test_a_snippet_never_passes_the_start_or_the_end_of_its_place() -> None:
    document = deck("alpha " * 30, "quince then more", "omega " * 30)
    assert passage(document, "quince") == ("slide=2", "quince then more")
    document = deck("alpha " * 30 + "quince", "omega " * 30)
    _, cut = passage(document, "quince")
    assert cut == ("alpha " * 30 + "quince")[-106:]


def test_offsets_count_characters() -> None:
    table = Element("table", SlideAnchor(4, False), None, "Count", rows=(("fig", "7"),))
    elements = (
        slide(1, "Two pears \U0001f350\U0001f350\U0001f350"),
        slide(2, "cafe\u0301 and Å"),
        slide(3, " "),
        table,
        slide(5, "last"),
    )
    document = Document("slides", elements)
    (chunk,) = chunks(document)
    for element, start in zip(elements, chunk.starts, strict=True):
        assert chunk.body[start:].startswith(element_text(element))
    for anchor, text in places(chunk.anchors, chunk.body, list(chunk.starts)):
        assert text == next(element_text(e) for e in elements if anchor_text(e.anchor) == anchor)
    assert passage(document, "last") == ("slide=5", "last")
    assert passage(document, "fig") == ("slide=4", "Count\nfig\t7")


def test_elements_of_one_anchor_are_one_place_and_notes_another() -> None:
    elements = (slide(1, "Title"), slide(1, "Body"), slide(1, "Spoken", notes=True))
    document = Document("slides", elements)
    assert passage(document, "body") == ("slide=1", "Title\n\nBody")
    assert passage(document, "spoken") == ("slide=1/notes", "Spoken")


def test_a_slide_longer_than_the_limit_keeps_its_anchor_in_each_piece() -> None:
    document = deck("apple " * 20, "tail")
    found = chunks(document, limit=50)
    assert len(found) > 2
    for chunk in found:
        for anchor, text in places(chunk.anchors, chunk.body, list(chunk.starts)):
            assert len(text) <= SNIPPET_CHARS
            assert stands_at(document, parse_anchor(anchor), text)


def test_each_of_300_slides_of_one_word_is_cited() -> None:
    document = deck(*(f"w{number:03}" for number in range(300)))
    found = chunks(document)
    assert [len(chunk.anchors) for chunk in found] == [MAX_ANCHORS, 300 - MAX_ANCHORS]
    assert [len(chunk.starts) for chunk in found] == [MAX_ANCHORS, 300 - MAX_ANCHORS]
    for number in range(300):
        chunk = found[number // MAX_ANCHORS]
        assert shown(chunk.anchors, chunk.body, list(chunk.starts), f"w{number:03}") == (
            (f"slide={number + 1}",),
            f"w{number:03}",
        )


# --- criterion 5: pages and lines -----------------------------------------------------------------


@pytest.mark.parametrize("layout", ["paged", "lines"])
def test_pages_and_lines_are_as_before(layout: str) -> None:
    kind: Any = PageAnchor if layout == "paged" else LineAnchor
    document = Document(
        layout, tuple(Element("text", kind(n, n), None, f"w{n}") for n in range(1, 301))
    )
    (chunk,) = chunks(document)
    assert chunk.starts == ()
    assert len(chunk.anchors) == MAX_ANCHORS
    assert chunk.anchors[-1] == anchor_text(kind(300, 300))
    found = shown(chunk.anchors, chunk.body, [], "w200")
    assert found is not None
    assert found[0] == chunk.anchors
    assert found[1].startswith(chunk.body[chunk.body.index("w200") - 100 :][:10])
    assert combined_search._anchor(found[0]) == kind(1, 300)


def test_an_empty_chunk_has_its_empty_passage() -> None:
    assert shown((), "", [], "word") == ((), "")


# --- criterion 6: malformed -----------------------------------------------------------------------

SLIDES = ("slide=1", "slide=2")
BODY = "secret one\n\ntwo"


@pytest.mark.parametrize(
    ("anchors", "starts"),
    [
        (SLIDES, None),
        (SLIDES, "0"),
        (SLIDES, (0, 12)),
        (SLIDES, [0, "12"]),
        (SLIDES, [0, 12.0]),
        (SLIDES, [False, 12]),
        (SLIDES, [0]),
        (SLIDES, [0, 6, 12]),
        ((), [0]),
        (SLIDES, [1, 12]),
        (SLIDES, [0, 0]),
        (("slide=1", "slide=2", "slide=3"), [0, 12, 6]),
        (SLIDES, [0, len(BODY) + 1]),
        (SLIDES, [0, -1]),
        (SLIDES, []),
        (("section=1",), []),
        (("sheet=Data!A1",), []),
        (("lines=1", "page=1"), []),
    ],
)
def test_malformed_starts_give_no_passage(anchors: tuple[str, ...], starts: object) -> None:
    assert shown(anchors, BODY, starts, "two") is None


def test_the_last_start_may_be_the_end_of_the_body() -> None:
    assert shown(SLIDES, "one\n\n", [0, 5], "one") == (("slide=1",), "one")


@pytest.mark.parametrize("starts", [[], [0, 12], [0], None, "canary"])
def test_an_anchor_that_does_not_parse_is_rejected_whatever_starts_holds(
    starts: object, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(IndexRejected) as caught:
        shown(("slide=1", "canary-anchor"), BODY, starts, "two")
    assert caught.value.__context__ is None
    for text in (str(caught.value), repr(caught.value), caplog.text):
        assert "canary" not in text
        assert "secret" not in text
        assert "12" not in text


@pytest.mark.parametrize(
    "anchors",
    [
        ["slide=1", "slide=2"],
        ["section=1", "section=1.1"],
        ["lines=1", "page=1"],
        ["slide=1", "lines=1"],
    ],
)
def test_mixed_anchors_are_not_cited(anchors: list[str]) -> None:
    with pytest.raises(IndexRejected):
        combined_search._anchor(anchors)


def test_equal_anchors_and_ranges_are_cited() -> None:
    assert combined_search._anchor(["section=2", "section=2"]) == SectionAnchor((2,))
    assert combined_search._anchor(["lines=4", "lines=2-3"]) == LineAnchor(2, 4)
    assert combined_search._anchor([]) is None
