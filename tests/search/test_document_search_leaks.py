"""The leak suite of the document query (M08-4 criteria 7, 8 and 9), on a real node and database.

Every asset carries ``LEAK-CANARY-<nnn>`` in its title, path and body, and every body holds the
word searched for. The catalog changes after indexing without another index job, so the index still
offers documents the caller may no longer see. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.principals import Subject
from brain.permissions.index_terms_policy import (
    FIELD_TERMS,
    FIELD_VERSION,
    IndexTerms,
    matches,
    principal_term,
    query_filter,
)
from brain.permissions.permission_policy import Freshness
from brain.search.document_search import DocumentResults
from brain.testing.fake_embedder import FakeEmbedder
from tests.permissions.leak.harness import serialise
from tests.search import query_support as q
from tests.search.support import ALICE, BOB, World, lines

EMPTY = serialise(DocumentResults((), False, None))
HOUR = Freshness(3_600)
EMBEDDER = FakeEmbedder(8)
PEOPLE: dict[str, Subject] = {"alice": q.alice(), "bob": q.bob(), "carol": q.person("fake:user/c")}


def canary(number: int) -> str:
    return f"LEAK-CANARY-{number:03d}"


@dataclass
class Corpus:
    world: World
    index: str = ""
    sources: list[UUID] = field(default_factory=list)
    outside: UUID | None = None
    ids: dict[str, UUID] = field(default_factory=dict)
    marks: dict[str, str] = field(default_factory=dict)
    # Who sees which asset; the marks of nobody's text are in no plan.
    plan: dict[str, tuple[str, ...]] = field(default_factory=dict)
    other_marks: list[str] = field(default_factory=list)

    def mark(self) -> str:
        return canary(len(self.marks) + len(self.other_marks) + 1)

    async def add(self, key: str, source: UUID, *seen_by: str, **values: Any) -> UUID:
        mark = self.marks[key] = self.mark()
        self.plan[key] = seen_by
        self.ids[key] = await self.world.add(
            source, key, lines(f"zebra {mark}"), title=f"t {mark}", path=f"p/{mark}.txt", **values
        )
        return self.ids[key]

    def shown(self, name: str) -> set[UUID]:
        return {self.ids[key] for key, seen_by in self.plan.items() if name in seen_by}

    def hidden(self, name: str) -> list[str]:
        marks = [mark for key, mark in self.marks.items() if name not in self.plan[key]]
        return marks + self.other_marks

    async def find(
        self, name: str, text: str = "zebra", *, vectors: bool = True, limit: int = 50
    ) -> tuple[DocumentResults, q.Tapped]:
        """The scope names every source but ``outside``, the disabled one included."""
        tap = q.Tapped()
        results = await q.find(
            self.world,
            text,
            *self.sources,
            who=PEOPLE[name],
            limit=limit,
            freshness=HOUR,
            embedder=EMBEDDER if vectors else None,
            transport=tap,
        )
        return results, tap


async def _build(world: World) -> Corpus:
    corpus = Corpus(world)
    main, disabled, outside = [await world.source() for _ in range(3)]
    corpus.sources, corpus.outside = [main, disabled], outside
    public = {"principals": ("public",)}
    await corpus.add("a1", main, "alice")
    await corpus.add("a2", main, "alice")
    await corpus.add("b1", main, "bob", principals=(BOB,))
    await corpus.add("both", main, "alice", "bob", principals=(ALICE, BOB))
    await corpus.add("open", main, "alice", "bob", "carol", **public)
    # (a) No usable evidence.
    await corpus.add("missing", main, principals=None)
    for status in ("unknown", "error"):
        await world.grant(await corpus.add(status, main, principals=None), (), status=status)
    platform = await corpus.add("platform", main)
    await world.execute(  # refused by the engine, so written past it
        "WITH bad AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "VALUES (%s, 'known', ARRAY['user:id/alice'], now()) RETURNING asset_id, id) "
        "UPDATE assets SET current_evidence_id = bad.id FROM bad WHERE assets.id = bad.asset_id",
        platform,
    )
    # (b) Two hours old, indexed under the one-day window of the settings.
    stale = await corpus.add("stale", main, principals=None)
    await world.grant(stale, (ALICE, "public"), age=timedelta(hours=2))
    await corpus.add("revoked", main)
    await corpus.add("deleted", main, **public)
    await corpus.add("disabled", disabled, **public)
    await corpus.add("outside", outside, **public)
    await corpus.add("changed", main)
    await corpus.add("version", main)
    await corpus.add("no-terms", main)
    for source in (main, disabled, outside):
        await world.run(source, EMBEDDER)
    corpus.index = await q.publish(world, EMBEDDER.space)
    await _after_indexing(corpus, main, disabled)
    return corpus


async def _after_indexing(corpus: Corpus, main: UUID, disabled: UUID) -> None:
    world = corpus.world
    documents = await world.documents()

    def stored(key: str) -> dict[str, Any]:
        return dict(documents[f"{corpus.ids[key]}:0"])

    await world.grant(corpus.ids["revoked"], (BOB,), age=timedelta())  # (c)
    corpus.plan["revoked"] = ()  # bob's: visible to him now, but the old terms are alice's
    await world.delete(main, "deleted")  # (d)
    await world.execute("UPDATE sources SET enabled = false WHERE id = %s", disabled)  # (e)
    # (g) The indexed text is of the revision before; the asset itself stays alice's.
    new = lines("zebra of the new revision")
    title = "the new title"
    await world.add(main, "changed", new, title=title, path="p/new.txt", kind="changed")
    version, bare = stored("version"), stored("no-terms")  # (i)
    version[FIELD_VERSION] = 2
    del bare[FIELD_TERMS]
    ghosts = {}  # (h) terms that match, an asset that never was
    terms = IndexTerms(1, (principal_term("public"),), main, uuid4(), 2**42).fields()
    for _ in range(2):
        mark, ghost = corpus.mark(), uuid4()
        corpus.other_marks.append(mark)
        text = {"title": f"t {mark}", "path": mark, "body": f"zebra {mark}"}
        ghosts[f"{ghost}:0"] = {**stored("open"), **terms, **text, "asset_id": str(ghost)}
        corpus.ids[f"ghost-{len(ghosts)}"] = ghost
    changes = {f"{corpus.ids['version']}:0": version, f"{corpus.ids['no-terms']}:0": bare}
    await q.put(world, corpus.index, changes | ghosts)


@pytest.fixture
async def corpus(world: World) -> Corpus:
    return await _build(world)


# The cases the index offers and ``verify_hits`` alone drops, by who is offered them.
OFFERED = ("stale", "deleted", "disabled", "ghost-1", "ghost-2")
NEVER = ("missing", "unknown", "error", "platform", "outside", "version", "no-terms")


@pytest.mark.anyio
@pytest.mark.parametrize("vectors", [True, False], ids=["hybrid", "keyword"])
@pytest.mark.parametrize("name", PEOPLE)
async def test_only_visible_assets_and_none_of_the_others_text(
    corpus: Corpus, name: str, vectors: bool
) -> None:
    results, tap = await corpus.find(name, vectors=vectors)
    assert len(tap.vector_searches) == int(vectors)
    assert set(q.ids(results)) == corpus.shown(name)
    assert corpus.shown(name)
    assert not results.more
    output = serialise(results)
    assert [mark for mark in corpus.hidden(name) if mark in output] == []
    for key, seen_by in corpus.plan.items():  # not vacuous: what is seen carries its canary
        assert (corpus.marks[key] in output) == (name in seen_by), key
    # Criterion 8: no text of an unverified document left the index.
    received = b"".join(done.received for done in tap.exchanges).decode()
    assert [mark for mark in corpus.hidden(name) if mark in received] == []
    (mget,) = tap.of("/_mget")
    assert {UUID(doc["_id"].split(":")[0]) for doc in mget.request["docs"]} == corpus.shown(name)
    # Each request offers the cases only the catalog can refuse, and no case the filter refuses.
    offered = [
        {hit["_source"]["asset_id"] for hit in done.answer["hits"]["hits"]} for done in tap.searches
    ]
    mine = (*OFFERED, "revoked", "changed") if name == "alice" else OFFERED
    for asked in offered:
        assert {str(corpus.ids[key]) for key in mine} <= asked
        assert not {str(corpus.ids[key]) for key in NEVER} & asked


@pytest.mark.anyio
async def test_the_revoked_document_still_matches_the_old_terms(corpus: Corpus) -> None:
    """(c) is not vacuous: by the index alone the revoked document is still alice's."""
    query = query_filter(
        PEOPLE["alice"], q.scope(PEOPLE["alice"], *corpus.sources), datetime.now(UTC)
    )
    assert query is not None
    documents = await corpus.world.documents(corpus.index)
    for key in ("revoked", "stale", "deleted", "disabled", "changed", "ghost-1"):
        assert matches(documents[f"{corpus.ids[key]}:0"], query), key


@pytest.mark.anyio
@pytest.mark.parametrize("vectors", [True, False], ids=["hybrid", "keyword"])
async def test_a_source_outside_the_scope_is_never_offered(corpus: Corpus, vectors: bool) -> None:
    results, tap = await corpus.find("carol", vectors=vectors)
    assert str(corpus.ids["outside"]) not in {asset for asset, _ in tap.candidates()}
    assert corpus.outside is not None
    corpus.sources.append(corpus.outside)
    results, _ = await corpus.find("carol", vectors=vectors)
    assert set(q.ids(results)) == {corpus.ids["open"], corpus.ids["outside"]}


# --- criterion 9: existence and counts ----------------------------------------------------------


@pytest.mark.anyio
async def test_no_answer_tells_that_a_hidden_document_exists(corpus: Corpus) -> None:
    hidden = [*corpus.hidden("alice")]
    for text in hidden:  # a word of invisible and of orphan documents only
        answer, tap = await corpus.find("alice", text.rsplit("-")[-1], vectors=False)
        assert serialise(answer) == EMPTY
        assert tap.of("/_mget") == []
    for text in ("wolverine", "", "zebra\x00"):
        assert serialise((await corpus.find("alice", text, vectors=False))[0]) == EMPTY


@pytest.mark.anyio
async def test_more_says_nothing_of_invisible_matches(world: World) -> None:
    source = await world.source()
    mine = await world.add(source, "mine", lines("heron"))
    lost = [await world.add(source, f"x{n}", lines("heron heron heron")) for n in range(50)]
    await world.run(source)
    await q.publish(world)
    for asset in lost:
        await world.grant(asset, (BOB,), age=timedelta())
    tap = q.Tapped()
    results = await q.find(world, "heron", source, limit=1, transport=tap)
    assert len(tap.candidates()) == 51
    assert (q.ids(results), results.more) == ([mine], False)
    await world.grant(lost[0], (ALICE,), age=timedelta())
    results = await q.find(world, "heron", source, limit=1)
    assert (len(results.hits), results.more) == (1, True)
