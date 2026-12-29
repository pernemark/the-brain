"""The same corpus and query give the same order of hits (M08-32 criteria 2, 4 and 5).

Two worlds hold the same synthetic texts under ids of their own, written in two orders, on a real
OpenSearch: what ties is put in order by path and title, not by id.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any
from uuid import UUID

import pytest

from brain.search.document_search import DocumentResults
from brain.testing import services
from brain.testing.fake_embedder import FakeEmbedder
from brain.testing.postgres import temporary_database
from tests.permissions.leak.harness import serialise
from tests.search import query_support as q
from tests.search.support import ALICE, BOB, World, lines

pytestmark = pytest.mark.anyio

Shown = list[tuple[str, str | None, list[tuple[int, tuple[str, ...], str]]]]


@pytest.fixture
async def other() -> AsyncIterator[World]:
    """A second world, with ids of its own."""
    with temporary_database(services.database_url()) as url:
        found = World(url)
        try:
            yield found
        finally:
            await found.drop_indexes()


def shown(results: DocumentResults) -> Shown:
    """What two worlds can be compared by: no id."""
    return [
        (
            hit.asset.path,
            hit.asset.title,
            [(one.chunk, one.anchors, one.snippet) for one in hit.passages],
        )
        for hit in results.hits
    ]


async def build(world: World, documents: Sequence[tuple[str, str]], **index: Any) -> UUID:
    """One source of ``(path, text)``, added and so written in the order given."""
    source = await world.source()
    for path, text in documents:
        await world.add(source, path, lines(text))
    await world.run(source, **index)
    return source


async def against_the_ids(world: World, documents: Sequence[tuple[str, str]], **index: Any) -> UUID:
    """:func:`build` with the ids in the reverse order of ``documents``, so that an order by id is
    the other one in every world and not only by chance."""
    source = await world.source()
    made = {await world.add(source, str(number)): str(number) for number in range(len(documents))}
    for asset, (path, text) in zip(sorted(made, reverse=True), documents, strict=True):
        await world.add(source, made[asset], lines(text), path=path, kind="changed")
    await world.run(source, **index)
    return source


async def both_orders(
    worlds: tuple[World, World],
    documents: Sequence[tuple[str, str]],
    query: str,
    *,
    built: Callable[..., Awaitable[UUID]] = build,
    **options: Any,
) -> tuple[list[DocumentResults], list[q.Tapped]]:
    answers, taps = [], []
    embedder = options.get("embedder")
    index = {} if embedder is None else {"embedder": embedder}
    for world, given in zip(worlds, (documents, documents[::-1]), strict=True):
        source = await built(world, given if built is build else documents, **index)
        await q.publish(world, None if embedder is None else embedder.space)
        tap = q.Tapped()
        answers.append(await q.find(world, query, source, limit=50, transport=tap, **options))
        taps.append(tap)
    return answers, taps


async def test_ties_in_one_list_are_in_the_order_of_the_items(world: World, other: World) -> None:
    documents = [(f"{name}.md", "heron counted here") for name in "abcdefghij"]
    documents += [(f"K/{name}.md", "heron heron heron") for name in "xy"]
    answers, (tap, _) = await both_orders((world, other), documents, "heron")
    (asked,) = tap.searches  # keyword only: one list, so nothing of the fusion
    scores = [hit["sort"][0] for hit in asked.answer["hits"]["hits"]]
    assert len(set(scores)) == 2, scores  # not vacuous: two groups of ties
    assert shown(answers[0]) == shown(answers[1])
    assert [path for path, _, _ in shown(answers[0])] == [
        "K/x.md",
        "K/y.md",
        *(f"{name}.md" for name in "abcdefghij"),
    ]


class Chosen(FakeEmbedder):
    """The query is nearest to the text of the pelican, then to the other."""

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        rest = (0.0,) * (self.space.dimension - 2)
        return tuple((1.0, 1.0, *rest) if "wolf" in text else (1.0, 0.0, *rest) for text in texts)


async def test_mirrored_ranks_of_two_lists_are_in_the_order_of_the_items(
    world: World, other: World
) -> None:
    """``b`` is first by the words (it repeats one), ``a`` by its vector."""
    embedder = Chosen(8)
    query = "heron count"
    documents = [
        ("a.md", "heron count pelican stork ibis crane egret"),
        ("b.md", "heron heron heron heron count wolf lynx bear boar"),
    ]
    answers, taps = await both_orders(
        (world, other), documents, query, built=against_the_ids, embedder=embedder
    )
    for tap, answer in zip(taps, answers, strict=True):
        paths = {str(hit.asset.id): hit.asset.path for hit in answer.hits}
        lists = [
            [paths[hit["_source"]["asset_id"]] for hit in done.answer["hits"]["hits"]]
            for done in tap.searches
        ]
        assert sorted(lists) == [["a.md", "b.md"], ["b.md", "a.md"]]  # not vacuous
    assert shown(answers[0]) == shown(answers[1])
    assert [path for path, _, _ in shown(answers[0])] == ["a.md", "b.md"]


@pytest.mark.parametrize("vectors", [True, False], ids=["hybrid", "keyword"])
async def test_hidden_documents_that_tie_change_no_byte(world: World, vectors: bool) -> None:
    """Scripted, so that the node's scores are what the case needs: the hidden documents have the
    scores of the visible ones, sort before and after them, and are first, between and last."""
    source = await world.source()
    made = {
        path: await world.add(source, path, principals=(BOB,) if "hidden" in path else (ALICE,))
        for path in ("0-hidden.md", "a.md", "b.md", "c.md", "z-hidden.md")
    }
    node = q.Node(world.alias)
    for asset in made.values():
        node.revisions[asset] = await q.revision_of(world, asset)

    def answer(*ranked: tuple[str, float]) -> dict[str, Any]:
        entries = []
        for path, score in ranked:
            entry = q.candidate(made[path], node.revisions[made[path]])
            entries.append({**entry, "sort": [score, str(made[path]), 0]})
        return q.found(entries)

    async def find(limit: int) -> str:
        embedder = FakeEmbedder(8) if vectors else None
        tap = q.Tapped(node)
        found = await q.find(world, "word", source, limit=limit, embedder=embedder, transport=tap)
        return serialise(found)

    # c alone is ahead by score in the keyword list; b and a tie, and mirror in the vector list.
    node.keyword = answer(("c.md", 3.0), ("b.md", 2.0), ("a.md", 2.0))
    node.vector = answer(("a.md", 0.9), ("b.md", 0.8), ("c.md", 0.7))
    alone = [await find(limit) for limit in (1, 2, 3, 50)]
    node.keyword = answer(
        ("0-hidden.md", 3.0),
        ("c.md", 3.0),
        ("z-hidden.md", 3.0),
        ("b.md", 2.0),
        ("0-hidden.md", 2.0),
        ("a.md", 2.0),
        ("z-hidden.md", 2.0),
    )
    node.vector = answer(
        ("z-hidden.md", 0.9),
        ("a.md", 0.9),
        ("0-hidden.md", 0.8),
        ("b.md", 0.8),
        ("z-hidden.md", 0.7),
        ("c.md", 0.7),
    )
    assert [await find(limit) for limit in (1, 2, 3, 50)] == alone

    # Mirrored ranks, and hidden documents above both in one list only: a rank taken before the
    # verification would put b first.
    node.keyword = answer(("b.md", 3.0), ("a.md", 2.0))
    node.vector = answer(("a.md", 0.9), ("b.md", 0.8))
    alone = [await find(limit) for limit in (1, 50)]
    node.vector = answer(("0-hidden.md", 0.9), ("z-hidden.md", 0.9), ("a.md", 0.9), ("b.md", 0.8))
    assert [await find(limit) for limit in (1, 50)] == alone


async def test_a_score_never_leaves_the_search(world: World) -> None:
    source = await build(world, [("a.md", "heron"), ("b.md", "heron heron stork")])
    await q.publish(world)
    tap = q.Tapped()
    results = await q.find(world, "heron", source, transport=tap)
    scores = [hit["sort"][0] for done in tap.searches for hit in done.answer["hits"]["hits"]]
    assert len(results.hits) == len(scores) == 2
    text = serialise(results) + repr(results) + "".join(map(repr, results.hits))
    assert [score for score in scores if str(score)[:6] in text] == []
