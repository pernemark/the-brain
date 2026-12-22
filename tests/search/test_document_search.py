"""The document query on a real node (M08-4 criteria 2, 3, 4, 5 and 11)."""

from __future__ import annotations

import dataclasses
import itertools
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.pq import TransactionStatus

from brain.core.embeddings import FAILURE_REASONS, EmbeddingSpace
from brain.core.principals import Subject
from brain.permissions.index_terms_policy import (
    FIELD_FRESH_UNTIL,
    IndexTerms,
    matches,
    principal_term,
    query_filter,
)
from brain.search import chunks_calc, document_search
from brain.search import document_query_policy as policy
from brain.search import index_mapping_policy as mapping
from brain.search.document_search import DocumentResults
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_answer_calc import candidates
from brain.search.search_errors import IndexRejected, IndexStale
from brain.testing.fake_embedder import FakeEmbedder, lexical_vector
from tests.permissions.leak.harness import CountingConnection
from tests.search import query_support as q
from tests.search.support import ALICE, BOB, World, lines

EMPTY = DocumentResults((), False, None)


async def _one(world: World, embedder: FakeEmbedder | None = None) -> tuple[UUID, UUID, str]:
    """A source with one asset, indexed and published."""
    source = await world.source()
    asset = await world.add(source, "a.md", lines("zebra crossing"))
    await world.run(source, embedder)
    index = await q.publish(world, embedder.space if embedder else None)
    return source, asset, index


# --- criterion 2: the index and its space -------------------------------------------------------


@pytest.mark.anyio
async def test_no_alias_is_the_empty_answer(world: World) -> None:
    tap = q.Tapped()
    assert await q.find(world, "zebra", uuid4(), transport=tap) == EMPTY
    assert [(done.method, done.path) for done in tap.exchanges] == [
        ("GET", f"/{world.alias}/_mapping")
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["keyword-index", "another-space", "no-embedder"])
async def test_vectors_need_the_space_of_the_index(world: World, case: str) -> None:
    built = None if case == "keyword-index" else FakeEmbedder(8)
    embedder = None if case == "no-embedder" else FakeEmbedder(16)
    source, asset, index = await _one(world, built)
    tap = q.Tapped()
    results = await q.find(world, "zebra", source, embedder=embedder, transport=tap)
    assert q.ids(results) == [asset]
    assert tap.vector_searches == []
    assert [done.path for done in tap.exchanges[1:]] == [f"/{index}/_search", f"/{index}/_mget"]
    assert embedder is None or embedder.calls == []


@pytest.mark.anyio
async def test_the_matching_space_embeds_the_query_once(world: World) -> None:
    source, asset, index = await _one(world, FakeEmbedder(8))
    embedder, tap = FakeEmbedder(8), q.Tapped()
    assert q.ids(await q.find(world, "zebra", source, embedder=embedder, transport=tap)) == [asset]
    assert embedder.calls == [(1, "query")]
    assert len(tap.vector_searches) == 1
    assert {done.path for done in tap.searches} == {f"/{index}/_search"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "how", ["two", "concrete", "mapping_version", "terms_version", "space_key", "no-generation"]
)
async def test_a_stale_index_is_never_searched(world: World, how: str) -> None:
    source, _, index = await _one(world)
    if how == "two":
        other = q.generation(world.alias)[:-1] + "9"
        await q.create(world, other)
        await q.point(world, index, other)
    elif how == "concrete":
        await world.call("DELETE", f"/{index}")
        await q.create(world, world.alias)
    elif how == "no-generation":
        await q.create(world, mapping.index_name(world.alias, None))
        await q.point(world, mapping.index_name(world.alias, None))
    else:
        meta = {**mapping.index_meta(None), how: True if how == "space_key" else 2}
        await world.call("PUT", f"/{index}/_mapping", {"_meta": meta})
    tap = q.Tapped()
    with pytest.raises(IndexStale):
        await q.find(world, "zebra", source, transport=tap)
    assert len(tap.exchanges) == 1


# --- criterion 3: the text and the limit --------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("text", ["", "   ", "x" * 513, "a\x00", "a\n", "a\x7f", "\ud800", 5, None])
async def test_a_refused_text_makes_no_request(world: World, text: Any) -> None:
    source, _, _ = await _one(world)
    embedder, tap = FakeEmbedder(8), q.Tapped()
    assert await q.find(world, text, source, embedder=embedder, transport=tap) == EMPTY
    assert tap.exchanges == []
    assert embedder.calls == []


@pytest.mark.anyio
async def test_512_characters_are_searched(world: World) -> None:
    source, asset, _ = await _one(world)
    text = "zebra " + "q" * 506
    assert len(text) == 512
    assert q.ids(await q.find(world, text, source)) == [asset]


@pytest.mark.anyio
async def test_more_words_than_the_node_takes_is_a_fixed_error(world: World) -> None:
    """OpenSearch 3.10.1 refuses a query of more than 1 024 clauses (words times fields)."""
    source = await world.source()
    words = [chr(0x4E00 + number) for number in range(512)]
    await world.add(source, "a.md", lines("".join(words)), title="".join(words))
    await world.run(source)
    await q.publish(world)
    assert len((await q.find(world, "".join(words[:100]), source)).hits) == 1
    with pytest.raises(IndexRejected):
        await q.find(world, "".join(words), source)


@pytest.mark.anyio
@pytest.mark.parametrize("text", ["zebra", ""])  # the limit is checked before the text
@pytest.mark.parametrize("limit", [0, 51, -1, True, 1.0, "5", None])
async def test_a_bad_limit_is_refused_first(world: World, limit: Any, text: str) -> None:
    tap = q.Tapped()
    with pytest.raises(ValueError, match=r"^limit must be an integer from 1 to 50$"):
        await q.find(world, text, uuid4(), limit=limit, transport=tap)
    assert tap.exchanges == []


class Moving(FakeEmbedder):
    """An embedder whose space changes once it has been asked for its key."""

    reads = 0

    def __getattribute__(self, name: str) -> Any:
        if name == "space":
            self.reads += 1
            if self.reads > 1:
                return EmbeddingSpace("fake-hash", "2", 8, "", "")
        return super().__getattribute__(name)


@pytest.mark.anyio
@pytest.mark.parametrize("how", [*FAILURE_REASONS, "too-long", "moved"])
async def test_no_usable_vector_is_a_keyword_search(world: World, how: str) -> None:
    source, asset, _ = await _one(world, FakeEmbedder(8))
    other = await world.add(source, "b.md")  # indexed for its vector alone
    embedder = FakeEmbedder(8, max_text_chars=8 if how == "too-long" else 8192)
    if how == "moved":
        embedder = Moving(8)
        embedder.reads = 0
    elif how != "too-long":
        embedder.fail_next(how)
    text = "zebra crossing"
    tap = q.Tapped()
    results = await q.find(world, text, source, embedder=embedder, transport=tap)
    assert results.hits == (await q.find(world, text, source)).hits
    assert q.ids(results) == [asset] != [other]
    assert tap.vector_searches == []
    assert len(embedder.calls) == (0 if how == "too-long" else 1)


# --- criterion 4: the filter equals the reference -----------------------------------------------

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
VEC = FakeEmbedder(8)
ZEBRA = list(lexical_vector("zebra", 8))


def _document(asset: UUID, perm: dict[str, object], vector: list[float]) -> dict[str, Any]:
    return {
        "asset_id": str(asset),
        "revision_id": str(uuid4()),
        "chunk": 0,
        "body": "zebra",
        "vector": vector,
        **perm,
    }


async def _asked(
    world: World, index: str, body: bytes, budget: int = policy.CANDIDATE_BUDGET
) -> list[UUID]:
    client = OpenSearchClient(world.settings)
    try:
        return [hit.asset_id for hit in candidates(await client.search(index, body), budget)]
    finally:
        await client.aclose()


async def _filter_corpus(world: World, sources: list[UUID]) -> tuple[str, dict[UUID, Any]]:
    held = [(), (ALICE,), (BOB,), ("public",), (ALICE, BOB)]
    fields: list[dict[str, object]] = [
        IndexTerms(version, tuple(map(principal_term, who)), source, None, NOW_MS + ms).fields()
        for who, source, version, ms in itertools.product(held, sources, (1, 2), (-1, 0, 1))
    ]
    whole = IndexTerms(1, (principal_term(ALICE),), sources[0], uuid4(), NOW_MS + 1).fields()
    fields += [{k: v for k, v in whole.items() if k != missing} for missing in whole]
    corpus = {uuid4(): perm for perm in fields}
    index = q.generation(world.alias, VEC.space)
    await q.create(world, index, VEC.space)
    await q.put(world, index, {f"{a}:0": _document(a, p, ZEBRA) for a, p in corpus.items()})
    assert len(corpus) <= policy.CANDIDATE_BUDGET
    return index, corpus


@pytest.mark.anyio
async def test_both_requests_filter_as_the_reference_does(world: World) -> None:
    sources = [uuid4(), uuid4(), uuid4()]
    index, corpus = await _filter_corpus(world, sources)
    subjects: list[Subject] = [q.alice(), q.bob(), q.person(ALICE, BOB), q.person("fake:user/none")]
    sizes = set()
    for subject, chosen in itertools.product(subjects, (sources[:1], sources[:2], sources[2:])):
        query = query_filter(subject, q.scope(subject, *chosen), NOW)
        assert query is not None
        expected = {asset for asset, perm in corpus.items() if matches(perm, query)}
        sizes.add(len(expected))
        for body in (policy.keyword_body(query, "zebra"), policy.vector_body(query, ZEBRA)):
            found = await _asked(world, index, body)
            assert len(found) == len(set(found))
            assert set(found) == expected
    assert min(sizes) > 0
    assert len(sizes) > 1


@pytest.mark.anyio
async def test_the_filter_applies_before_the_nearest_are_chosen(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy, "CANDIDATE_BUDGET", 3)
    source = uuid4()
    index = q.generation(world.alias, VEC.space)
    await q.create(world, index, VEC.space)
    shown = IndexTerms(1, (principal_term(ALICE),), source, None, NOW_MS + 1).fields()
    hidden = {**shown, FIELD_FRESH_UNTIL: NOW_MS}
    far = [value + 0.5 for value in ZEBRA]
    near = {uuid4(): _document(uuid4(), hidden, ZEBRA) for _ in range(10)}
    wanted = [uuid4() for _ in range(3)]
    await q.put(
        world,
        index,
        {str(key): value for key, value in near.items()}
        | {f"{asset}:0": _document(asset, shown, far) for asset in wanted},
    )
    query = query_filter(q.alice(), q.scope(q.alice(), source), NOW)
    assert query is not None
    for body in (policy.vector_body(query, ZEBRA), policy.keyword_body(query, "zebra")):
        assert sorted(await _asked(world, index, body, 3)) == sorted(wanted)
    everything = dataclasses.replace(query, fresh_after_ms=0)
    nearest = await _asked(world, index, policy.vector_body(everything, ZEBRA), 3)
    assert not set(nearest) & set(wanted)  # the hidden ones are nearer: the case is not vacuous


# --- criterion 5: relevance ---------------------------------------------------------------------


@pytest.mark.anyio
async def test_words_identifiers_and_titles_are_found(world: World) -> None:
    source = await world.source()
    plain = await world.add(source, "plain.md", lines("the quick brown fox"))
    snake = await world.add(source, "snake.md", lines("the order_id column"))
    call = await world.add(source, "call.md", lines("then call Foo.bar() twice"))
    near = await world.add(source, "near.md", lines("the foo.bar setting"))
    titled = await world.add(source, "t.md", lines("nothing here"), title="Quarterly heron count")
    await world.run(source)
    await q.publish(world)
    results = await q.find(world, "fox", source)
    assert q.ids(results) == [plain]
    assert results.hits[0].passages[0].snippet == "the quick brown fox"
    assert results.hits[0].passages[0].anchors == ("lines=1",)
    assert results.hits[0].revision_id == await q.revision_of(world, plain)
    assert results.hits[0].asset.path == "plain.md"
    assert results.fresh_until is not None
    assert q.ids(await q.find(world, "order_id", source)) == [snake]
    assert q.ids(await q.find(world, "Foo.bar()", source)) == [call, near]
    results = await q.find(world, "heron", source)
    assert q.ids(results) == [titled]
    assert [p.snippet for p in results.hits[0].passages] == ["nothing here"]
    assert await q.find(world, "wolverine", source) == EMPTY


@pytest.mark.anyio
async def test_a_title_takes_one_place_whatever_the_size(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 12)
    source = await world.source()
    words = (f"part {number:05}" for number in range(500))
    large = await world.add(source, "l.md", lines(*words), title="Heron")
    small = await world.add(source, "s.md", lines("one heron"))
    await world.run(source)
    await q.publish(world)
    assert len(await world.of(large)) == 500
    tap = q.Tapped()
    assert set(q.ids(await q.find(world, "heron", source, transport=tap))) == {large, small}
    assert sorted(tap.candidates()) == sorted([(str(large), 0), (str(small), 0)])


@pytest.mark.anyio
async def test_a_chunk_is_found_by_its_vector_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 20)
    monkeypatch.setattr(policy, "_TEXT_FIELDS", ("headings",))  # the keyword request finds nothing
    source = await world.source()
    embedder = FakeEmbedder(256)
    await world.add(source, "a.md", lines("alpha beta gamma"))
    wanted = await world.add(source, "b.md", lines("delta epsilon zeta", "eta theta iota"))
    await world.run(source, embedder)
    await q.publish(world, embedder.space)
    results = await q.find(world, "eta theta iota", source, embedder=embedder)
    assert q.ids(results)[0] == wanted
    first = results.hits[0].passages[0]
    assert (first.chunk, first.anchors, first.snippet) == (1, ("lines=2",), "eta theta iota")


@pytest.mark.anyio
async def test_passages_are_the_best_three_with_their_anchors(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 24)
    source = await world.source()
    texts = [
        "heron a b c d",
        "nothing at all here",
        "heron heron heron",
        "heron heron x",
        "heron and nothing else",
    ]
    asset = await world.add(source, "a.md", lines(*texts))
    await world.run(source)
    await q.publish(world)
    tap = q.Tapped()
    (hit,) = (await q.find(world, "heron", source, transport=tap)).hits
    order = [chunk for _, chunk in tap.candidates()]
    assert sorted(order) == [0, 2, 3, 4]
    assert [passage.chunk for passage in hit.passages] == order[:3]
    assert order[0] != 0  # not simply the order of the document
    for passage in hit.passages:
        assert passage.anchors == (f"lines={passage.chunk + 1}",)
        assert passage.snippet == texts[passage.chunk]
    assert hit.asset.id == asset


# --- criterion 11: one snapshot -----------------------------------------------------------------


@pytest.mark.anyio
async def test_the_search_runs_in_the_callers_read_only_snapshot(world: World) -> None:
    source, asset, _ = await _one(world, FakeEmbedder(8))
    async with world.connect() as conn:
        await conn.set_autocommit(True)
        await conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        counting, tap = CountingConnection(conn), q.Tapped()
        seen: list[tuple[str, int]] = []
        tap.after = lambda done: seen.append((done.path.rsplit("/")[-1], counting.statements))
        results = await q.find(
            world, "zebra", source, embedder=FakeEmbedder(8), transport=tap, conn=counting
        )
        assert q.ids(results) == [asset]
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        assert seen[:3] == [("_mapping", 0), ("_search", 0), ("_search", 0)]
        assert seen[3][0] == "_mget"
        assert seen[3][1] == counting.statements > 0  # nothing is read after the text
        for text, sources in (("", [source]), ("zebra", []), ("wolverine", [source])):
            counting.statements = 0
            assert await q.find(world, text, *sources, conn=counting) == EMPTY
            assert counting.statements == 0
        await conn.execute("COMMIT")


def test_the_pipeline_has_no_logger() -> None:
    for module in (document_search, policy):
        assert not {"logging", "log", "logger", "structlog"} & set(vars(module))
