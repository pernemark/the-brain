"""Through ``search``, the snippet holds the answer that stands after a licence header, and the
citation is that of the chunk (M12-122 criterion 4), also when the answer follows the words of the
query (M12-126 criterion 1), and a word is looked for as it was written (criterion 2): real
OpenSearch and PostgreSQL."""

from __future__ import annotations

import pytest

from brain.extraction.anchors import Anchor, LineAnchor, PageAnchor, SlideAnchor
from brain.extraction.document import Document, Element
from tests.search import query_support as q
from tests.search.combined_support import Both

pytestmark = pytest.mark.anyio

HEADER = (
    "Licensed to the Orchard Guild under one or more agreements. See the notice that is\n"
    "distributed with this work for what is owned by whom. The Guild licenses this file\n"
    "to you under the terms of the licence; you may not use it except as the licence says.\n"
    "Unless it is required by law or agreed in writing, the work is given as it is, without\n"
    "any warranty of any kind. See the licence for the words that are the rule of the whole.\n"
)
ANSWER = "Forty days is the default timeout of a harvest."
QUESTION = "What is the default timeout of the harvest?"

AFTER = "The default timeout of a harvest is forty days."
# More of the text, without a word of the query, so that a window can end right after its words.
MORE = "Crops that run longer get stopped, and all goods gathered by then get kept. " * 3


def _lines(*tail: str) -> Document:
    elements = [Element("text", LineAnchor(1, 5), None, HEADER)]
    elements += [Element("text", LineAnchor(n, n), None, one) for n, one in enumerate(tail, 7)]
    return Document("lines", tuple(elements))


def _page(*tail: str) -> Document:
    text = "\n".join((HEADER, *tail))
    return Document("paged", (Element("text", PageAnchor(3, 3), None, text),))


@pytest.mark.parametrize(
    ("document", "anchor", "answer"),
    [
        (_lines(ANSWER), LineAnchor(1, 7), ANSWER),
        (_page(ANSWER), PageAnchor(3, 3), ANSWER),
        (_lines(AFTER), LineAnchor(1, 7), "forty days"),
        (_lines(AFTER, MORE), LineAnchor(1, 8), "forty days"),
        (_page(AFTER), PageAnchor(3, 3), "forty days"),
        (_page(AFTER, MORE), PageAnchor(3, 3), "forty days"),
    ],
)
async def test_the_snippet_holds_the_answer_after_the_header(
    both: Both, document: Document, anchor: Anchor, answer: str
) -> None:
    source = await both.world.source()
    await both.world.add(source, "rules", document, title="Guild ledger")
    await both.world.run(source)
    await q.publish(both.world)
    (hit,) = (await both.search(QUESTION, source)).hits
    (piece,) = hit.pieces
    assert piece.anchor == anchor  # the range of the chunk, as before
    assert answer in piece.text
    assert len(piece.text) <= 300


PROSE = "The loader of the orchard is written by hand and is kept small on purpose. " * 6
OLD, NEW = "int c; keeps the count of the crates.", "The loader is built with C++ today."


@pytest.mark.parametrize(
    ("document", "anchor"),
    [
        (
            Document(
                "lines",
                (
                    Element("text", LineAnchor(1, 1), None, OLD),
                    Element("text", LineAnchor(2, 2), None, PROSE),
                    Element("text", LineAnchor(3, 3), None, NEW),
                ),
            ),
            LineAnchor(1, 3),
        ),
        (
            Document(
                "slides",
                (
                    Element("text", SlideAnchor(1, False), None, OLD),
                    Element("text", SlideAnchor(2, False), None, NEW),
                ),
            ),
            SlideAnchor(2, False),
        ),
    ],
)
async def test_a_word_is_shown_and_cited_as_it_was_written(
    both: Both, document: Document, anchor: Anchor
) -> None:
    source = await both.world.source()
    await both.world.add(source, "rules", document, title="Guild ledger")
    await both.world.run(source)
    await q.publish(both.world)
    (hit,) = (await both.search("C++", source)).hits
    (piece,) = hit.pieces
    assert piece.anchor == anchor
    assert "C++" in piece.text
