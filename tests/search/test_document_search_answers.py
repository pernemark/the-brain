"""Crafted answers of the node over a real catalog (M08-4 criteria 8, 9 and 10)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.search import opensearch_client
from brain.search.document_search import DocumentResults
from brain.search.search_errors import IndexRejected, IndexUnavailable, SearchError
from brain.testing.fake_embedder import FakeEmbedder
from tests.permissions.leak.harness import serialise
from tests.search import query_support as q
from tests.search.support import ALICE, BOB, World

EMPTY = DocumentResults((), False, None)
MARK = "LEAK-CANARY-900"


class Stage:
    """Assets of one source, visible to alice but for those of ``hidden``, and a scripted node."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.node = q.Node(world.alias)

    async def make(self, names: str, hidden: str = "") -> dict[str, UUID]:
        self.source = await self.world.source()
        made: dict[str, UUID] = {}
        for name in names:
            who = (BOB,) if name in hidden else (ALICE,)
            title = f"{name} {MARK}"
            made[name] = await self.world.add(self.source, name, title=title, principals=who)
            self.node.revisions[made[name]] = await q.revision_of(self.world, made[name])
        return made

    def hits(self, *wanted: tuple[UUID, int]) -> dict[str, Any]:
        return q.found(q.candidate(a, self.node.revisions[a], chunk) for a, chunk in wanted)

    async def find(self, text: str = "word", limit: int = 10) -> DocumentResults:
        self.tap = q.Tapped(self.node)
        return await q.find(
            self.world,
            text,
            self.source,
            limit=limit,
            embedder=FakeEmbedder(8),
            transport=self.tap,
        )


@pytest.fixture
def stage(world: World) -> Stage:
    return Stage(world)


# --- criterion 9: order and counts --------------------------------------------------------------


@pytest.mark.anyio
async def test_an_invisible_candidate_never_moves_a_visible_one(stage: Stage) -> None:
    made = await stage.make("ABX", hidden="X")
    # The order of A and B must not follow from their ids: A is the lower one.
    a, b = sorted((made["A"], made["B"]))
    x = made["X"]
    stage.node.keyword = stage.hits((b, 0), (x, 0), (a, 0))
    stage.node.vector = stage.hits((a, 0), (b, 0))
    with_hidden = await stage.find()
    assert q.ids(with_hidden) == [a, b]
    stage.node.keyword = stage.hits((b, 0), (a, 0))
    assert serialise(await stage.find()) == serialise(with_hidden)


@pytest.mark.anyio
async def test_passages_are_chosen_by_positions_among_verified_candidates(stage: Stage) -> None:
    made = await stage.make("ABVWXYZ", hidden="VWXYZ")
    a, b = made["A"], made["B"]
    invisible = [(made[name], 0) for name in "VWXYZ"]
    # Chunk 1 is first among the visible keyword hits and sixth in the node's list; chunk 2 is
    # second in the vector list. Raw positions would put chunk 2 first.
    stage.node.keyword = stage.hits(*invisible, (a, 1))
    stage.node.vector = stage.hits((b, 0), (a, 2))
    results = await stage.find()
    (hit,) = [hit for hit in results.hits if hit.asset.id == a]
    assert [passage.chunk for passage in hit.passages] == [1, 2]
    stage.node.keyword = stage.hits((a, 1))
    assert serialise(await stage.find()) == serialise(results)


@pytest.mark.anyio
async def test_an_invisible_candidate_never_changes_which_passages_are_kept(stage: Stage) -> None:
    made = await stage.make("AX", hidden="X")
    a, x = made["A"], made["X"]
    stage.node.keyword = stage.hits(*((x, chunk) for chunk in range(9)), (a, 8), (a, 7))
    stage.node.vector = stage.hits(*((a, chunk) for chunk in range(4)))
    (hit,) = (await stage.find()).hits
    assert [passage.chunk for passage in hit.passages] == [0, 8, 1]


@pytest.mark.anyio
async def test_more_counts_verified_assets(stage: Stage) -> None:
    hidden = "".join(chr(0x100 + number) for number in range(50))
    made = await stage.make("AB" + hidden, hidden=hidden)
    lost = [(made[name], 0) for name in hidden]
    stage.node.keyword = stage.hits(*lost, (made["A"], 0))
    results = await stage.find(limit=1)
    assert (q.ids(results), results.more) == ([made["A"]], False)
    stage.node.keyword = stage.hits(*lost, (made["A"], 0), (made["B"], 0))
    results = await stage.find(limit=1)
    assert (q.ids(results), results.more) == ([made["A"]], True)
    assert not (await stage.find(limit=2)).more


@pytest.mark.anyio
async def test_reprs_hold_counts_only(stage: Stage) -> None:
    made = await stage.make("A")
    stage.node.keyword = stage.hits((made["A"], 0))
    results = await stage.find()
    (hit,) = results.hits
    assert repr(results) == "<DocumentResults n=1>"
    assert repr(hit) == "<DocumentHit passages=1>"
    assert repr(hit.passages[0]) == "<Passage chunk=0>"


# --- criterion 8: the multi-get -----------------------------------------------------------------


@pytest.mark.anyio
async def test_a_document_rewritten_in_between_gives_no_passage(stage: Stage) -> None:
    made = await stage.make("ABC")
    a, b, c = made["A"], made["B"], made["C"]
    stage.node.keyword = stage.hits((a, 0), (b, 0), (b, 1), (c, 0))

    def rewritten(body: dict[str, Any]) -> dict[str, Any]:
        answer = stage.node.documents(body)
        for doc in answer["docs"]:
            if doc["_id"] in (f"{a}:0", f"{b}:0"):
                doc["_source"]["revision_id"] = str(UUID(int=7))
                doc["_source"]["body"] = MARK
        return answer

    stage.node.mget = rewritten
    results = await stage.find(limit=2)
    # A has no text left: it is not in the hits, C does not take its place, `more` is unchanged.
    assert q.ids(results) == [b]
    assert [passage.chunk for passage in results.hits[0].passages] == [1]
    assert results.more
    assert MARK not in results.hits[0].passages[0].snippet


# --- criterion 10: errors -----------------------------------------------------------------------


def _with(key: str, value: Any) -> dict[str, Any]:
    return {**q.found([]), key: value}


def _refused(status: int) -> httpx.Response:
    return httpx.Response(status, json={"error": {"reason": MARK}})


FAILURES: dict[str, tuple[Callable[[], Any], type[SearchError]]] = {
    "connection": (lambda: httpx.ConnectError(MARK), IndexUnavailable),
    "time-out": (lambda: httpx.ReadTimeout(MARK), IndexUnavailable),
    "503": (lambda: _refused(503), IndexUnavailable),
    "timed-out": (lambda: _with("timed_out", True), IndexUnavailable),
    "failed-shard": (lambda: _with("_shards", {"failed": 1, "why": MARK}), IndexUnavailable),
    "400": (lambda: _refused(400), IndexRejected),
    "404": (lambda: _refused(404), IndexRejected),
    "302": (lambda: _refused(302), IndexRejected),
    "a-list": (lambda: [MARK], IndexRejected),
    "not-json": (lambda: httpx.Response(200, text=MARK), IndexRejected),
    "hits-no-list": (lambda: _with("hits", {"hits": MARK}), IndexRejected),
    "too-many": (lambda: _with("hits", {"hits": [MARK] * 201}), IndexRejected),
    "too-large": (
        lambda: httpx.Response(200, content=b" " * (opensearch_client.MAX_RESPONSE_BYTES + 1)),
        IndexRejected,
    ),
    "deep": (lambda: httpx.Response(200, content=b"[" * 200_000), IndexRejected),
}


@pytest.mark.anyio
@pytest.mark.parametrize("at", ["keyword", "vector", "mget"])
@pytest.mark.parametrize("name", FAILURES)
async def test_a_failure_is_a_fixed_error(
    stage: Stage, caplog: pytest.LogCaptureFixture, name: str, at: str
) -> None:
    make, error = FAILURES[name]
    if at == "mget" and name in ("timed-out", "failed-shard", "hits-no-list", "too-many"):
        error = IndexRejected  # no list of documents
    made = await stage.make("A")
    stage.node.keyword = stage.hits((made["A"], 0))
    if at == "mget":
        stage.node.mget = lambda _: make()
    else:
        setattr(stage.node, at, make())
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SearchError) as raised:
        await stage.find(text=MARK)
    assert type(raised.value) is error
    assert str(raised.value) == error.text
    assert raised.value.args == (error.text,)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert MARK not in "".join(f"{r.getMessage()}{r.args}{r.exc_info}" for r in caplog.records)


@pytest.mark.anyio
async def test_a_malformed_candidate_is_dropped_and_the_others_kept(stage: Stage) -> None:
    made = await stage.make("AB")
    good = stage.hits((made["A"], 0), (made["B"], 0))["hits"]["hits"]
    bad = {"_source": {**good[0]["_source"], "asset_id": str(made["A"]).upper()}}
    stage.node.keyword = q.found([good[0], bad, None, good[1]])
    assert q.ids(await stage.find()) == [made["A"], made["B"]]


@pytest.mark.anyio
async def test_nothing_verified_asks_for_no_text(stage: Stage) -> None:
    made = await stage.make("X", hidden="X")
    stage.node.keyword = stage.hits((made["X"], 0))
    assert await stage.find() == EMPTY
    assert stage.tap.of("/_mget") == []
