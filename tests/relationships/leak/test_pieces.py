"""M09-11 criterion 4 (carry-over (b)): the walk's reads in more than one piece.

``traversal.PIECE`` is monkeypatched to 2 and ``traversal.MAX_HITS`` to 3, so that
``store_reads.current_revisions``, ``store_reads.edges`` and ``verify_hits`` each run in more
than one piece on a small SYNTHETIC graph: R -> N0..N6 at hop 1, and at hop 2 edges between
frontier nodes that fall in different pieces (N6 -> N0, N4 -> N1) and one to a new node
(N2 -> Z), so that the order of the pieces differs from the store's order and one edge is read
by two pieces.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import evidence
from brain.permissions import hit_verification
from brain.relationships import store_reads, traversal
from brain.relationships import vocabulary_policy as vocab
from brain.relationships.related_types import Related
from tests.relationships.leak.graph_corpus import (
    OTHERS,
    READERS,
    WINDOW,
    Graph,
    link,
    new_canary,
    public_view,
    url,
)
from tests.relationships.leak.oracle import differential
from tests.relationships.support import AConn, Doc, new_enabled_source

pytestmark = pytest.mark.anyio


class Spies:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[tuple[str, list[UUID]]] = []
        real_edges, real_current = store_reads.edges, store_reads.current_revisions
        real_verify = hit_verification.verify_hits

        async def edges(conn: AConn, ids: Any, **kw: Any) -> Any:
            self.events.append(("edges", list(ids)))
            return await real_edges(conn, ids, **kw)

        async def current(conn: AConn, ids: Any) -> Any:
            self.events.append(("current", list(ids)))
            return await real_current(conn, ids)

        async def verify(conn: AConn, subject: Any, scope: Any, hits: Any, **kw: Any) -> Any:
            self.events.append(("verify", [hit.asset_id for hit in hits]))
            return await real_verify(conn, subject, scope, hits, **kw)

        monkeypatch.setattr(store_reads, "edges", edges)
        monkeypatch.setattr(store_reads, "current_revisions", current)
        monkeypatch.setattr(traversal, "verify_hits", verify)

    def of(self, kind: str) -> list[list[UUID]]:
        return [ids for name, ids in self.events if name == kind]

    def current_per_hop(self) -> list[list[list[UUID]]]:
        """The ``current_revisions`` calls between one edges read and the next."""
        hops: list[list[list[UUID]]] = [[]]
        for name, ids in self.events:
            if name == "edges":
                hops.append([])
            elif name == "current":
                hops[-1].append(ids)
        return hops


@pytest.fixture
def pieces(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    with monkeypatch.context() as patch:
        yield patch


def patched(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(traversal, "PIECE", 2)
    patch.setattr(traversal, "MAX_HITS", 3)


class PieceGraph:
    """The graph of this file; ``hidden`` adds edges whose only evidence is on H."""

    def __init__(self, graph: Graph, root: Doc, nodes: list[Doc], h: Doc | None) -> None:
        self.graph, self.root, self.nodes, self.h = graph, root, nodes, h
        self.rels: list[UUID] = []

    @property
    def scope_on(self) -> Any:
        return self.graph.scope()

    scope_off = scope_on

    async def switch_on(self) -> None:
        assert self.h is not None
        await _grant(self.graph, self.h, OTHERS)

    async def remove(self) -> None:
        cursor = await self.graph.conn.execute(
            "DELETE FROM relationship_evidence WHERE relationship_id = ANY(%s)", (self.rels,)
        )
        assert cursor.rowcount == len(self.rels) > 0
        cursor = await self.graph.conn.execute(
            "DELETE FROM relationships WHERE id = ANY(%s)", (self.rels,)
        )
        assert cursor.rowcount == len(self.rels)

    async def switch_off(self) -> None:
        assert self.h is not None
        await _grant(self.graph, self.h, READERS)


async def _grant(graph: Graph, doc: Doc, principal: str) -> None:
    await evidence.record(graph.conn, doc.asset_id, "known", [principal], graph.read_at())


async def build(conn: AConn, *, hidden: bool) -> PieceGraph:
    graph = Graph(conn)
    graph.sources = [await new_enabled_source(conn)]
    source = graph.sources[0]
    root = await graph.doc(source, "root")
    nodes = sorted([await graph.doc(source, f"n{i}") for i in range(7)], key=lambda d: d.asset_id)
    z = await graph.doc(source, "z")
    for i, node in enumerate(nodes):
        graph.say(root, link(root, url(f"pieces/n{i}"), node, n=i + 1))
    graph.say(nodes[6], link(nodes[6], url("pieces/n0"), nodes[0]))
    graph.say(nodes[4], link(nodes[4], url("pieces/n1"), nodes[1]))
    graph.say(nodes[2], link(nodes[2], url("pieces/z"), z))
    h = None
    if hidden:
        h = await graph.doc(source, "h", hidden_hop=1)
        targets = [await graph.doc(source, f"x{i}", hidden_hop=min(i + 1, 2)) for i in range(3)]
        keys = []
        for i, (subject, target) in enumerate(
            zip((root, nodes[3], nodes[5]), targets, strict=True)
        ):
            key = new_canary("key")
            graph.part.canaries.append((key, 1 if i == 0 else 2))
            keys.append((subject, url(key)))
            graph.say(h, link(subject, url(key), target, n=i + 1))
    await graph.flush()
    built = PieceGraph(graph, root, nodes, h)
    if hidden:
        for i, (subject, key) in enumerate(keys):
            rel = await graph.rel(subject, key)
            built.rels.append(rel)
            graph.part.rels.append((rel, 1 if i == 0 else 2))
    return built


async def exact_minimum(conn: AConn, result: Related) -> datetime:
    """D-j: the earliest ``read_at + window`` over the root, the nodes and the evidence assets."""
    shown = {node.id for node in result.nodes}
    shown |= {row.asset.id for edge in result.edges for row in edge.evidence}
    cursor = await conn.execute(
        "SELECT min(e.read_at) FROM assets a JOIN permission_evidence e "
        "ON e.id = a.current_evidence_id WHERE a.id = ANY(%s)",
        (list(shown),),
    )
    row = await cursor.fetchone()
    assert row is not None
    earliest: datetime = row[0]
    return earliest + timedelta(seconds=WINDOW)


def test_the_default_piece_is_max_edges() -> None:
    assert traversal.PIECE == vocab.MAX_EDGES


async def test_more_than_one_piece_changes_nothing_shown(
    aconn: AConn, pieces: pytest.MonkeyPatch
) -> None:
    built = await build(aconn, hidden=False)
    whole = await built.graph.call(built.root.asset_id)
    assert len(whole.edges) == 10
    patched(pieces)
    spies = Spies(pieces)
    cut = await built.graph.call(built.root.asset_id)
    assert public_view(cut) == public_view(whole)
    assert cut.fresh_until is not None
    assert cut.fresh_until <= await exact_minimum(aconn, whole)
    reads = spies.of("edges")
    assert reads[0] == [built.root.asset_id]
    hop2 = reads[1:5]
    assert len(hop2) == 4
    assert all(1 <= len(ids) <= 2 for ids in hop2)
    assert sorted(i for ids in hop2 for i in ids) == sorted(n.asset_id for n in built.nodes)
    assert all(len(ids) <= 2 for ids in reads)
    per_hop = spies.current_per_hop()
    assert max(len(calls) for calls in per_hop) > 1
    assert all(len(ids) <= 2 for calls in per_hop for ids in calls)
    verified = spies.of("verify")
    assert len(verified) > 1
    assert all(len(ids) <= 3 for ids in verified)
    every = [i for ids in verified for i in ids]
    assert len(every) == len(set(every))


async def test_more_than_one_piece_with_hidden_edges(
    aconn: AConn, pieces: pytest.MonkeyPatch
) -> None:
    built = await build(aconn, hidden=True)
    whole_ctl = await built.graph.call(built.root.asset_id)
    await built.switch_on()
    whole = await built.graph.call(built.root.asset_id)
    await built.switch_off()
    assert public_view(whole_ctl) != public_view(whole)
    patched(pieces)
    spies = Spies(pieces)
    outputs = await differential(built)
    assert public_view(outputs.out1) == public_view(whole)
    assert len(spies.of("edges")) > 4
