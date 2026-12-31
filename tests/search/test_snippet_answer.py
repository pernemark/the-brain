"""Through ``search``, the snippet holds the answer that stands after a licence header, and the
citation is that of the chunk (M12-122 criterion 4), and that a word is shown and cited as it was
written (M12-126 criterion 2): real OpenSearch and PostgreSQL."""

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

MARKDOWN = Document(
    "lines",
    (
        Element("text", LineAnchor(1, 5), None, HEADER),
        Element("text", LineAnchor(7, 7), None, ANSWER),
    ),
)
PDF = Document("paged", (Element("text", PageAnchor(3, 3), None, HEADER + "\n" + ANSWER),))


@pytest.mark.parametrize(
    ("document", "anchor"), [(MARKDOWN, LineAnchor(1, 7)), (PDF, PageAnchor(3, 3))]
)
async def test_the_snippet_holds_the_answer_after_the_header(
    both: Both, document: Document, anchor: Anchor
) -> None:
    source = await both.world.source()
    await both.world.add(source, "rules", document, title="Guild ledger")
    await both.world.run(source)
    await q.publish(both.world)
    (hit,) = (await both.search(QUESTION, source)).hits
    (piece,) = hit.pieces
    assert piece.anchor == anchor  # the range of the chunk, as before
    assert ANSWER in piece.text
    assert len(piece.text) <= 300


PROSE = "The loader of the orchard is written by hand and is kept small on purpose. " * 6
OLD, NEW = "The loader is built with int c; counters.", "The loader is built with C++ today."


@pytest.mark.parametrize("query", ["C++", "Is it built with C++?"])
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
    both: Both, document: Document, anchor: Anchor, query: str
) -> None:
    source = await both.world.source()
    await both.world.add(source, "rules", document, title="Guild ledger")
    await both.world.run(source)
    await q.publish(both.world)
    (hit,) = (await both.search(query, source)).hits
    (piece,) = hit.pieces
    assert piece.anchor == anchor
    assert "C++" in piece.text
