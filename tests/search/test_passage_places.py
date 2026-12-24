"""A passage of a deck, a Word document or a workbook cites the place it stands, through
``search`` (M08-21 criteria 2, 3, 6 and 7): real OpenSearch and PostgreSQL, synthetic documents."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.extraction.anchor_calc import parse_anchor
from brain.extraction.anchors import Anchor, SectionAnchor, SheetAnchor, SlideAnchor
from brain.extraction.document import Document, Element
from brain.extraction.excerpt_calc import stands_at
from brain.search import index_mapping_policy as mapping
from brain.search import search_answer_calc
from brain.search.search_errors import IndexStale
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import query_support as q
from tests.search import rebuild_support
from tests.search.combined_support import Both, Changed
from tests.search.support import World

pytestmark = pytest.mark.anyio


def _element(anchor: Anchor, text: str, **values: Any) -> Element:
    section = anchor if isinstance(anchor, SectionAnchor) and anchor.path != (0,) else None
    return Element(values.pop("kind", "text"), anchor, section, text, **values)


def _deck() -> Document:
    return Document(
        "slides",
        (
            _element(SlideAnchor(1, False), "Orchard plan"),
            _element(SlideAnchor(2, False), "Cellar rules"),
            _element(SlideAnchor(2, True), "Mention the ladders", kind="notes"),
            _element(SlideAnchor(3, False), "Winter work: prune in February"),
        ),
    )


def _word() -> Document:
    before, first, inner, second = (SectionAnchor(path) for path in ((0,), (1,), (1, 1), (2,)))
    return Document(
        "sections",
        (
            _element(before, "Opening remarks"),
            _element(first, "Orchards", kind="heading", level=1),
            _element(first, "Apples grow in rows"),
            _element(inner, "Espaliers", kind="heading", level=2),
            _element(inner, "Pears grow on walls"),
            _element(second, "Cellars", kind="heading", level=1),
            _element(second, "Medlars stay dark"),
        ),
    )


DATA = SheetAnchor("Data", 1, 1, 2, 2)
OTHER = SheetAnchor("Other", 1, 1, 2, 1)


def _workbook() -> Document:
    return Document(
        "sheets",
        (
            Element("sheet", DATA, None, "", rows=(("fruit", "count"), ("quince", "7"))),
            Element("sheet", OTHER, None, "", rows=(("tool",), ("secateurs",))),
        ),
    )


DOCUMENTS = {"deck": _deck(), "word": _word(), "workbook": _workbook()}
CASES: list[tuple[str, str, Anchor, str]] = [
    ("deck", "February", SlideAnchor(3, False), "February"),
    ("deck", "ladders", SlideAnchor(2, True), "ladders"),
    ("word", "Medlars", SectionAnchor((2,)), "Medlars"),
    ("word", "walls", SectionAnchor((1, 1)), "walls"),
    ("word", "remarks", SectionAnchor((0,)), "remarks"),
    ("workbook", "secateurs", OTHER, "secateurs"),
]


async def _indexed(world: World, documents: dict[str, Document]) -> tuple[UUID, dict[UUID, str]]:
    source = await world.source()
    made = {}
    for name, document in documents.items():
        made[await world.add(source, name, document, title=f"Ledger of {name}")] = name
    await world.run(source)
    await q.publish(world)
    return source, made


async def test_each_hit_cites_exactly_its_place(both: Both) -> None:
    source, made = await _indexed(both.world, DOCUMENTS)
    assert len(await both.world.documents()) == len(DOCUMENTS)  # one chunk each
    for name, word, anchor, held in CASES:
        (hit,) = (await both.search(word, source)).hits
        assert made[hit.facts.asset.id] == name
        (piece,) = hit.pieces
        assert piece.anchor == anchor, word
        assert held in piece.text
        assert stands_at(DOCUMENTS[name], anchor, piece.text)


@pytest.mark.parametrize("how", ["title", "vector"])
async def test_a_hit_with_no_word_in_a_place_shows_the_first_that_is_not_blank(
    both: Both, how: str
) -> None:
    anchors = [SlideAnchor(number, False) for number in (1, 2, 3)]
    blank = Element("table", anchors[0], None, "", rows=((" ",),))
    elements = (blank, *map(_element, anchors[1:], ["Orchard plan", "Cellar rules"]))
    deck = Document("slides", elements)
    source = await both.world.source()
    await both.world.add(source, "deck", deck, title="Zebra ledger")
    embedder = FakeEmbedder(8) if how == "vector" else None
    await both.world.run(source, embedder)
    await q.publish(both.world, None if embedder is None else embedder.space)
    query = "zebra" if how == "title" else "giraffe"
    (hit,) = (await both.search(query, source, embedder=embedder)).hits
    (piece,) = hit.pieces
    assert (piece.anchor, piece.text) == (SlideAnchor(2, False), "Orchard plan")


@pytest.mark.parametrize("starts", ["missing", [0], "no list"])
async def test_a_stored_chunk_whose_starts_do_not_fit_is_left_out(both: Both, starts: Any) -> None:
    source, _ = await _indexed(both.world, {"deck": _deck()})

    def broken(request: httpx.Request, answer: Any) -> Any:
        for doc in answer.get("docs", []):
            if starts == "missing":
                del doc["_source"]["starts"]
            else:
                doc["_source"]["starts"] = starts
        return answer

    assert (await both.search("February", source, documents=Changed(broken))).hits == ()


async def test_the_offsets_are_stored_and_not_searched(world: World) -> None:
    await _indexed(world, {"deck": _deck()})
    (stored,) = (await world.documents()).values()
    assert stored["starts"] == [0, 14, 28, 49]
    for anchor, start in zip(stored["anchors"], stored["starts"], strict=True):
        assert parse_anchor(anchor)
        assert stored["body"][start:][:1].isupper()
    query = {"query": {"term": {"starts": 14}}}
    assert (await world.call("POST", f"/{world.alias}/_search", query)).status_code == 400


async def test_an_index_of_version_1_is_stale_until_rebuilt(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as old:
        old.setattr(mapping, "MAPPING_VERSION", 1)
        old.setattr(search_answer_calc, "MAPPING_VERSION", 1)
        source, _ = await _indexed(world, {"deck": _deck()})
    assert "-m1-" in await world.index()
    with pytest.raises(IndexStale):
        await q.find(world, "February", source)
    with pytest.raises(IndexStale):
        await world.run(source)
    await rebuild_support.rebuild(world)
    await world.refresh()
    assert "-m2-" in await world.index()
    (hit,) = (await q.find(world, "February", source)).hits
    assert [passage.anchors for passage in hit.passages] == [("slide=3",)]
