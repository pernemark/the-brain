"""M09-10 criteria 2, 6 and 8: the walk, its budget and pieces, and ``current_revisions``.

Real PostgreSQL. Every asset is synthetic; in criterion 2 every asset is visible to the subject.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Sequence
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from brain.permissions.hit_verification import MAX_HITS, verify_hits
from brain.relationships import store, store_reads, traversal
from brain.relationships import vocabulary_policy as vocab
from brain.relationships.claims import Claim
from brain.relationships.errors import InvalidClaim
from brain.relationships.related_types import Related
from tests.relationships.support import (
    ALICE,
    FRESHNESS,
    READERS,
    AConn,
    BulkEdge,
    CountingConnection,
    Doc,
    bulk_docs,
    bulk_edges,
    claim,
    count,
    delete_asset,
    grant,
    marked_doc,
    new_doc,
    new_enabled_source,
    new_revision,
    scope_for,
    serialise,
)

pytestmark = pytest.mark.anyio
LINK = frozenset({"link"})


class Graph:
    """Visible synthetic assets in one source, and claims written through ``store.record``."""

    def __init__(self, conn: AConn, source_id: UUID) -> None:
        self.conn, self.source_id = conn, source_id

    async def doc(self, marker: str = "doc", *principals: str) -> Doc:
        found = await marked_doc(self.conn, self.source_id, f"{marker}-{uuid4()}")
        await grant(self.conn, found.asset_id, *(principals or (READERS,)))
        return found

    async def say(self, evidence: Doc, *claims: Claim) -> None:
        await store.record(self.conn, evidence.ref, LINK, list(claims))

    async def walk(self, root: UUID, **kw: Any) -> Related:
        options: dict[str, Any] = {"predicates": None, "depth": 1, "limit": 100}
        options.update(kw)
        return await traversal.related(
            self.conn,
            ALICE,
            scope_for(ALICE, self.source_id),
            root,
            freshness=FRESHNESS,
            **options,
        )


def link(subject: Doc, target: Doc, n: int = 0, predicate: str = "links_to") -> Claim:
    return claim(
        subject.asset_id,
        f"url:example.test/{target.asset_id}/{n}",
        obj=target.asset_id,
        predicate=predicate,
        line=n + 1,
    )


@pytest.fixture
async def graph(aconn: AConn) -> Graph:
    return Graph(aconn, await new_enabled_source(aconn))


def pairs(result: Related) -> list[tuple[int, UUID, UUID | None]]:
    return [(e.hop, e.subject_asset_id, e.object_asset_id) for e in result.edges]


# ---- criterion 2: the walk ------------------------------------------------------------------


async def test_depth_counts_hops_in_both_directions(graph: Graph) -> None:
    x, r, a, b, c = [await graph.doc() for _ in range(5)]
    for subject, target in ((x, r), (r, a), (a, b), (b, c)):
        await graph.say(subject, link(subject, target))
    one = await graph.walk(r.asset_id, depth=1)
    assert sorted(pairs(one)) == sorted([(1, x.asset_id, r.asset_id), (1, r.asset_id, a.asset_id)])
    two = await graph.walk(r.asset_id, depth=2)
    assert pairs(two)[2:] == [(2, a.asset_id, b.asset_id)]
    three = await graph.walk(r.asset_id, depth=3)
    assert pairs(three)[3:] == [(3, b.asset_id, c.asset_id)]
    assert three.more is False
    assert three.conflicts == ()


async def test_a_cycle_is_visited_once(graph: Graph, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = await graph.doc(), await graph.doc()
    await graph.say(a, link(a, b))
    await graph.say(b, link(b, a))
    calls: list[list[UUID]] = []
    real = store_reads.edges

    async def spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        calls.append(list(asset_ids))
        return await real(conn, asset_ids, **kw)

    monkeypatch.setattr(store_reads, "edges", spy)
    result = await graph.walk(a.asset_id, depth=3)
    assert len(result.edges) == 2
    assert {e.hop for e in result.edges} == {1}
    assert len({e.id for e in result.edges}) == 2
    assert calls == [[a.asset_id], [b.asset_id]]
    assert [n.id for n in result.nodes] == [a.asset_id, b.asset_id]


async def test_the_predicates_filter_applies_at_every_hop(graph: Graph) -> None:
    r, a, b, c, d = [await graph.doc() for _ in range(5)]
    await graph.say(r, link(r, a), link(r, d, predicate="depends_on"))
    await graph.say(a, link(a, b, predicate="depends_on"), link(a, c))
    everything = await graph.walk(r.asset_id, depth=2)
    assert len(everything.edges) == 4
    only = await graph.walk(r.asset_id, depth=2, predicates=frozenset({"links_to"}))
    assert {(e.subject_asset_id, e.object_asset_id) for e in only.edges} == {
        (r.asset_id, a.asset_id),
        (a.asset_id, c.asset_id),
    }
    assert {e.predicate for e in only.edges} == {"links_to"}


async def test_nodes_hold_the_root_first_then_endpoints_by_hop_and_id(graph: Graph) -> None:
    r, a1, a2, b1, b2 = [await graph.doc() for _ in range(5)]
    await graph.say(r, link(r, a1), link(r, a2))
    await graph.say(a1, link(a1, b1), link(a1, b2))
    first = await graph.walk(r.asset_id, depth=2)
    hop_one = sorted([a1.asset_id, a2.asset_id])
    hop_two = sorted([b1.asset_id, b2.asset_id])
    assert [n.id for n in first.nodes] == [r.asset_id, *hop_one, *hop_two]
    assert first.root is not None
    assert first.root.id == r.asset_id
    ids = {e.subject_asset_id for e in first.edges} | {e.object_asset_id for e in first.edges}
    assert ids <= {n.id for n in first.nodes}
    assert [e.hop for e in first.edges] == [1, 1, 2, 2]
    assert serialise(first) == serialise(await graph.walk(r.asset_id, depth=2))


async def test_limit_counts_shown_edges(graph: Graph) -> None:
    r = await graph.doc()
    targets = [await graph.doc() for _ in range(3)]
    await graph.say(r, *(link(r, t, n) for n, t in enumerate(targets)))
    over = await graph.walk(r.asset_id, limit=2)
    assert (len(over.edges), over.more) == (2, True)
    exact = await graph.walk(r.asset_id, limit=3)
    assert (len(exact.edges), exact.more) == (3, False)
    assert [e.id for e in over.edges] == [e.id for e in exact.edges[:2]]
    assert {n.id for n in over.nodes} == {r.asset_id} | {
        e.object_asset_id for e in over.edges if e.object_asset_id
    }


BAD_ARGUMENTS: list[dict[str, Any]] = [
    {"depth": 0},
    {"depth": 4},
    {"depth": True},
    {"depth": 1.0},
    {"limit": 0},
    {"limit": 1001},
    {"limit": True},
    {"limit": "5"},
    {"predicates": {"links_to"}},
    {"predicates": frozenset({"unknown_predicate"})},
    {"predicates": ("links_to",)},
]


@pytest.mark.parametrize("bad", BAD_ARGUMENTS)
async def test_bad_arguments_raise_before_any_read(aconn: AConn, bad: dict[str, Any]) -> None:
    counting = CountingConnection(aconn)
    options: dict[str, Any] = {"predicates": None, "depth": 1, "limit": 10, **bad}
    with pytest.raises(ValueError, match=r"^(depth|limit|predicates) must be ") as raised:
        await traversal.related(
            cast(AConn, counting),
            ALICE,
            scope_for(ALICE, uuid4()),
            uuid4(),
            freshness=FRESHNESS,
            **options,
        )
    assert str(raised.value) in {
        "depth must be an integer from 1 to 3",
        "limit must be an integer from 1 to 1000",
        "predicates must be None or a frozenset of known predicates",
    }
    assert counting.statements == 0


# ---- criterion 6: budget, batches and pieces ------------------------------------------------


def test_the_constants() -> None:
    assert traversal.CANDIDATE_BUDGET == 10_000
    assert traversal.CANDIDATE_BUDGET <= vocab.MAX_EDGES
    assert (traversal.MAX_DEPTH, traversal.MAX_LIMIT) == (3, 1000)


def test_truncated_is_never_read_in_the_traversal() -> None:
    tree = ast.parse(inspect.getsource(traversal))
    names = [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
    names += [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]
    assert "truncated" not in names
    assert "truncated" not in strings


async def test_the_budget_stops_the_walk_without_a_signal(
    graph: Graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = await graph.doc()
    targets = [await graph.doc() for _ in range(5)]
    await graph.say(r, *(link(r, t, n) for n, t in enumerate(targets)))
    full = await graph.walk(r.asset_id)
    monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", 3)
    cut = await graph.walk(r.asset_id)
    assert [e.id for e in cut.edges] == [e.id for e in full.edges[:3]]
    assert (cut.more, cut.conflicts, cut.root) == (False, (), full.root)
    assert [n.id for n in cut.nodes] == [
        r.asset_id,
        *sorted(e.object_asset_id for e in cut.edges if e.object_asset_id),
    ]
    assert cut.fresh_until is not None


async def test_the_budget_is_cumulative_over_hops(
    graph: Graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, a1, a2, b = [await graph.doc() for _ in range(4)]
    await graph.say(r, link(r, a1), link(r, a2))
    await graph.say(a1, link(a1, b))
    calls: list[int] = []
    real = store_reads.edges

    async def spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        calls.append(kw["limit"])
        return await real(conn, asset_ids, **kw)

    monkeypatch.setattr(store_reads, "edges", spy)
    monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", 2)
    result = await graph.walk(r.asset_id, depth=3)
    assert calls == [2]
    assert len(result.edges) == 2
    calls.clear()
    monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", 4)
    await graph.walk(r.asset_id, depth=3)
    assert calls[:2] == [4, 2]


@pytest.mark.usefixtures("set_read_off")
async def test_batches_hold_at_most_max_hits_and_no_asset_twice(
    graph: Graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, v = await graph.doc(), await graph.doc()
    await graph.say(r, link(r, v))
    alone = serialise(await graph.walk(r.asset_id))
    hidden = await bulk_docs(graph.conn, graph.source_id, 1200, "HIDDEN-OBJECT")
    papers = await bulk_docs(graph.conn, graph.source_id, 1200, "HIDDEN-EVIDENCE")
    await bulk_edges(
        graph.conn,
        [
            BulkEdge(r.asset_id, f"asset:{h.asset_id}", h.asset_id, [p])
            for h, p in zip(hidden, papers, strict=True)
        ],
    )
    batches: list[list[UUID]] = []
    real = verify_hits

    async def spy(conn: AConn, subject: Any, scope: Any, hits: Any, **kw: Any) -> Any:
        batches.append([hit.asset_id for hit in hits])
        return await real(conn, subject, scope, hits, **kw)

    monkeypatch.setattr(traversal, "verify_hits", spy)
    crowded = await graph.walk(r.asset_id)
    assert serialise(crowded) == alone
    assert "HIDDEN-" not in serialise(crowded)
    assert all(len(batch) <= MAX_HITS for batch in batches)
    every = [asset_id for batch in batches for asset_id in batch]
    assert len(every) == len(set(every)) >= 2401
    assert len(batches) >= 4


@pytest.mark.usefixtures("set_read_off")
async def test_pieces_keep_every_capped_call_within_its_cap(
    graph: Graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, v = await graph.doc(), await graph.doc()
    await graph.say(r, link(r, v))
    alone = serialise(await graph.walk(r.asset_id))
    subjects = await bulk_docs(graph.conn, graph.source_id, 3500, "HIDDEN-SUBJECT")
    first = await bulk_docs(graph.conn, graph.source_id, 3500, "HIDDEN-FIRST")
    second = await bulk_docs(graph.conn, graph.source_id, 3500, "HIDDEN-SECOND")
    await bulk_edges(
        graph.conn,
        [
            BulkEdge(s.asset_id, f"url:example.test/in/{n}", r.asset_id, [f, g])
            for n, (s, f, g) in enumerate(zip(subjects, first, second, strict=True))
        ],
    )
    revisions: list[list[UUID]] = []
    hits: list[int] = []
    reads: list[int] = []
    real_revisions, real_verify, real_edges = (
        store_reads.current_revisions,
        verify_hits,
        store_reads.edges,
    )

    async def revisions_spy(conn: AConn, asset_ids: Sequence[UUID]) -> dict[UUID, UUID]:
        revisions.append(list(asset_ids))
        return await real_revisions(conn, asset_ids)

    async def verify_spy(conn: AConn, subject: Any, scope: Any, batch: Any, **kw: Any) -> Any:
        hits.append(len(batch))
        return await real_verify(conn, subject, scope, batch, **kw)

    async def edges_spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        reads.append(len(asset_ids))
        return await real_edges(conn, asset_ids, **kw)

    monkeypatch.setattr(store_reads, "current_revisions", revisions_spy)
    monkeypatch.setattr(traversal, "verify_hits", verify_spy)
    monkeypatch.setattr(store_reads, "edges", edges_spy)
    crowded = await graph.walk(r.asset_id)
    assert serialise(crowded) == alone
    assert all(len(ids) <= vocab.MAX_EDGES for ids in revisions)
    evidence_ids = {d.asset_id for d in first + second}
    assert not evidence_ids & {i for ids in revisions for i in ids}
    assert all(n <= MAX_HITS for n in hits)
    assert sum(hits) >= 10_500
    assert all(n <= vocab.MAX_EDGES for n in reads)


@pytest.mark.usefixtures("set_read_on")
async def test_with_the_set_read_no_hidden_asset_reaches_a_batch(
    graph: Graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, v = await graph.doc(), await graph.doc()
    await graph.say(r, link(r, v))
    alone = serialise(await graph.walk(r.asset_id))
    hidden = await bulk_docs(graph.conn, graph.source_id, 1200, "HIDDEN-OBJECT")
    papers = await bulk_docs(graph.conn, graph.source_id, 1200, "HIDDEN-EVIDENCE")
    await bulk_edges(
        graph.conn,
        [
            BulkEdge(r.asset_id, f"asset:{h.asset_id}", h.asset_id, [p])
            for h, p in zip(hidden, papers, strict=True)
        ],
    )
    batches: list[list[UUID]] = []
    real = verify_hits

    async def spy(conn: AConn, subject: Any, scope: Any, hits: Any, **kw: Any) -> Any:
        batches.append([hit.asset_id for hit in hits])
        return await real(conn, subject, scope, hits, **kw)

    monkeypatch.setattr(traversal, "verify_hits", spy)
    crowded = await graph.walk(r.asset_id)
    assert serialise(crowded) == alone
    assert all(len(batch) <= MAX_HITS for batch in batches)
    every = [asset_id for batch in batches for asset_id in batch]
    assert sorted(every) == sorted({r.asset_id, v.asset_id})

    # Batches are still cut when what may be seen is more than one batch holds.
    seen = await bulk_docs(graph.conn, graph.source_id, MAX_HITS + 100, "shown")
    for doc in seen:
        await grant(graph.conn, doc.asset_id, READERS)
    await bulk_edges(
        graph.conn,
        [BulkEdge(r.asset_id, f"url:example.test/v/{d.asset_id}", d.asset_id, [r]) for d in seen],
    )
    batches.clear()
    await graph.walk(r.asset_id)
    assert len(batches) >= 3  # the root, then two batches at least
    assert all(len(batch) <= MAX_HITS for batch in batches)
    every = [asset_id for batch in batches for asset_id in batch]
    assert len(every) == len(set(every)) == len(seen) + 2
    assert not {d.asset_id for d in hidden + papers} & set(every)


@pytest.mark.usefixtures("set_read_on")
async def test_with_the_set_read_pieces_keep_their_caps_and_hidden_ids_stay_out(
    graph: Graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, v = await graph.doc(), await graph.doc()
    await graph.say(r, link(r, v))
    alone = serialise(await graph.walk(r.asset_id))
    subjects = await bulk_docs(graph.conn, graph.source_id, 3500, "HIDDEN-SUBJECT")
    first = await bulk_docs(graph.conn, graph.source_id, 3500, "HIDDEN-FIRST")
    second = await bulk_docs(graph.conn, graph.source_id, 3500, "HIDDEN-SECOND")
    await bulk_edges(
        graph.conn,
        [
            BulkEdge(s.asset_id, f"url:example.test/in/{n}", r.asset_id, [f, g])
            for n, (s, f, g) in enumerate(zip(subjects, first, second, strict=True))
        ],
    )
    asked: dict[str, list[list[UUID]]] = {"candidates": [], "edges": [], "current_revisions": []}
    checked: list[list[UUID]] = []
    real_verify = verify_hits

    def spied(name: str) -> None:
        real = getattr(store_reads, name)

        async def spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
            asked[name].append(list(asset_ids))
            return await real(conn, asset_ids, **kw)

        monkeypatch.setattr(store_reads, name, spy)

    async def verify_spy(conn: AConn, subject: Any, scope: Any, batch: Any, **kw: Any) -> Any:
        checked.append([hit.asset_id for hit in batch])
        return await real_verify(conn, subject, scope, batch, **kw)

    for name in asked:
        spied(name)
    monkeypatch.setattr(traversal, "verify_hits", verify_spy)
    crowded = await graph.walk(r.asset_id)
    assert serialise(crowded) == alone
    assert all(calls for calls in asked.values())
    assert all(len(ids) <= vocab.MAX_EDGES for calls in asked.values() for ids in calls)
    assert all(len(batch) <= MAX_HITS for batch in checked)
    hidden = {d.asset_id for d in subjects + first + second}
    reached = {i for ids in asked["current_revisions"] + checked for i in ids}
    assert not hidden & reached


# ---- criterion 8: current_revisions ---------------------------------------------------------


async def test_current_revisions_gives_live_fetched_revisions_only(
    aconn: AConn, source_id: UUID
) -> None:
    live = await new_doc(aconn, source_id)
    deleted = await new_doc(aconn, source_id)
    await delete_asset(aconn, deleted.asset_id)
    failed, skipped = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await new_revision(aconn, failed.asset_id, status="failed")
    await new_revision(aconn, skipped.asset_id, status="skipped")
    tombstone = UUID(
        str(
            (
                await (
                    await aconn.execute(
                        "INSERT INTO assets (source_id, external_id, path, deleted_at) "
                        "VALUES (%s, %s, 'gone.md', now()) RETURNING id",
                        (source_id, f"x-{uuid4()}"),
                    )
                ).fetchone()
            )[0]  # type: ignore[index]
        )
    )
    never = uuid4()
    asked = [live, deleted, failed, skipped]
    found = await store_reads.current_revisions(
        aconn, [d.asset_id for d in asked] + [tombstone, never]
    )
    assert found == {live.asset_id: live.revision_id}
    assert await store_reads.current_revisions(aconn, []) == {}
    assert await count(aconn, "assets", "id = %s", (never,)) == 0


class TextId(str):
    """A ``str`` subclass (never accepted as ids)."""


@pytest.mark.parametrize(
    "bad",
    [
        [uuid4() for _ in range(vocab.MAX_EDGES + 1)],
        [uuid4(), str(uuid4())],
        [uuid4(), TextId(uuid4())],
        TextId(uuid4()),
        {uuid4()},
    ],
)
async def test_current_revisions_refuses_bad_ids_before_any_read(aconn: AConn, bad: Any) -> None:
    counting = CountingConnection(aconn)
    with pytest.raises(InvalidClaim):
        await store_reads.current_revisions(cast(AConn, counting), bad)
    assert counting.statements == 0


def test_current_revisions_selects_no_content_column() -> None:
    query = store_reads._CURRENT_REVISIONS
    for column in ("title", "path", "canonical_url", "current_evidence_id", "content", "owner"):
        assert column not in query
