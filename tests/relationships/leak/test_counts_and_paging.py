"""M09-11 criteria 5 and 6 (carry-over (d) and (e)): counts, ``more``, conflicts and the budget.

SYNTHETIC graph: R -> A -> B -> C. Each of R, A and B has two visible out-edges, with keys
``.../m-b`` (to the next node of the path) and ``.../m-d`` (to a leaf), and three hidden ones,
with keys ``.../m-a-...``, ``.../m-c-...`` and ``.../m-e-...``: before, between and after the
visible ones in store order (subject, predicate, object key). Every hidden edge's only evidence is
on H. The differential comparison of decision 2 implies that the edge, node and conflict counts
and ``more`` are equal with and without the hidden edges.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import pytest

from brain.relationships import store, store_reads, traversal
from tests.relationships.leak.graph_corpus import (
    EMBEDDING,
    OLGA,
    OTHERS,
    Graph,
    link,
    new_canary,
    public_view,
    url,
)
from tests.relationships.leak.oracle import differential
from tests.relationships.leak.scenarios import OnH
from tests.relationships.support import AConn, new_enabled_source

pytestmark = pytest.mark.anyio
VISIBLE = 6


async def ladder(conn: AConn) -> OnH:
    graph = Graph(conn)
    graph.sources = [await new_enabled_source(conn)]
    source = graph.sources[0]
    path = [await graph.doc(source, name) for name in ("root", "a", "b", "c")]
    leaves = [await graph.doc(source, f"leaf{i}") for i in range(3)]
    h = await graph.doc(source, "h", hidden_hop=1)
    hidden: list[tuple[int, str]] = []
    for hop in (1, 2, 3):
        subject = path[hop - 1]
        graph.say(subject, link(subject, url("m-b"), path[hop]))
        graph.say(subject, link(subject, url("m-d"), leaves[hop - 1], n=2))
        for n, letter in enumerate("ace"):
            key = url(f"m-{letter}-{new_canary('key')}")
            graph.part.canaries.append((key[len(url("")) :], hop))
            graph.say(h, link(subject, key, None, n=10 * hop + n))
            hidden.append((hop, key))
    await graph.flush()
    scenario = OnH(graph, path[0], h)
    for hop, key in hidden:
        await scenario.hide(path[hop - 1], key, hop)
    return scenario


async def test_hidden_edges_before_between_and_after_change_nothing(aconn: AConn) -> None:
    outputs = await differential(await ladder(aconn))
    assert len(outputs.out1.edges) == VISIBLE
    assert len(outputs.ctl1.edges) == VISIBLE + 9
    assert [e.hop for e in outputs.out1.edges] == [1, 1, 2, 2, 3, 3]


@pytest.mark.parametrize(("limit", "more"), [(VISIBLE, False), (VISIBLE - 1, True)])
async def test_limit_and_more(aconn: AConn, limit: int, more: bool) -> None:
    outputs = await differential(await ladder(aconn), limit=limit, complete_control=False)
    assert outputs.out1.more is more
    assert len(outputs.out1.edges) == limit


@pytest.mark.usefixtures("set_read_off")
async def test_the_budget_counted_over_all_hops(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = await ladder(aconn)
    await scenario.switch_on()
    read: list[int] = []
    real = store_reads.edges

    async def spy(conn: AConn, ids: Sequence[UUID], **kw: Any) -> Any:
        found = await real(conn, ids, **kw)
        read.append(len(found.edges))
        return found

    monkeypatch.setattr(store_reads, "edges", spy)
    unpatched = await scenario.graph.call(scenario.root.asset_id)
    budget = sum(read)  # hidden plus visible candidates, over all three hops
    assert len(read) == 3  # one read per hop: the budget is spent at hops 1, 2 and 3
    monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", budget)
    read.clear()
    at_budget = await scenario.graph.call(scenario.root.asset_id)
    assert sum(read) == budget  # the call ran exactly at the budget
    assert public_view(at_budget) == public_view(unpatched)
    await scenario.switch_off()
    outputs = await differential(scenario)
    assert len(outputs.out1.edges) == VISIBLE


@pytest.mark.usefixtures("set_read_on")
async def test_the_budget_counts_hidden_candidates_with_the_set_read(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = await ladder(aconn)
    await scenario.switch_on()
    rows: list[int] = []
    counted: list[int] = []
    real_edges, real_candidates = store_reads.edges, store_reads.candidates

    async def edges_spy(conn: AConn, ids: Sequence[UUID], **kw: Any) -> Any:
        found = await real_edges(conn, ids, **kw)
        rows.append(len(found.edges))
        return found

    async def candidates_spy(conn: AConn, ids: Sequence[UUID], **kw: Any) -> Any:
        found = await real_candidates(conn, ids, **kw)
        counted.append(found.count)
        return found

    async def everything(*args: Any, **kw: Any) -> frozenset[UUID]:
        assets: bytes = args[3]
        return frozenset(UUID(bytes=assets[at : at + 16]) for at in range(0, len(assets), 16))

    monkeypatch.setattr(store_reads, "edges", edges_spy)
    monkeypatch.setattr(store_reads, "candidates", candidates_spy)
    with monkeypatch.context() as off:
        off.setattr(traversal, "not_hidden", everything)
        await scenario.graph.call(scenario.root.asset_id)
    budget_off = sum(rows)
    rows.clear()
    counted.clear()
    unpatched = await scenario.graph.call(scenario.root.asset_id)
    assert len(counted) == 3
    assert sum(counted) == budget_off
    assert sum(rows) < budget_off  # the hidden ones have no rows
    monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", budget_off)
    counted.clear()
    at_budget = await scenario.graph.call(scenario.root.asset_id)
    assert sum(counted) == budget_off
    assert public_view(at_budget) == public_view(unpatched)
    await scenario.switch_off()


async def test_budget_side_channel_is_above_budget_only(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accepted follow-up of M09-10, "Side channel above the budget" (``docs/work/M09-11.md``,
    Out of scope): with more candidate edges than ``CANDIDATE_BUDGET``, hidden candidates use up
    the budget, so what is shown can depend on them. Nothing asserts invariance there. Recorded,
    not asserted either way: above the budget ``more`` can turn false where the graph without the
    hidden candidates gives true, and hops 2 and 3 can read fewer candidates. This test asserts
    only that a depth-1 call succeeds, shows nothing hidden, and shows a prefix (D-h order) of
    what the same graph without the hidden candidates shows."""
    budget = 5
    graph = Graph(aconn)
    graph.sources = [await new_enabled_source(aconn)]
    source = graph.sources[0]
    root, h = await graph.doc(source, "root"), await graph.doc(source, "h", grant=[OTHERS])
    for n, name in enumerate(("v1", "v2", "v3")):
        graph.say(root, link(root, url(f"s-{n * 2 + 1}-{name}"), None, n=n + 1))
    keys = [url(f"s-{n}-{new_canary('key')}") for n in (0, 0, 0, 2, 2, 2)]
    for n, key in enumerate(keys):
        graph.say(h, link(root, key, None, n=n + 10))
    await graph.flush()
    scenario = OnH(graph, root, h)
    for key in keys:
        await scenario.hide(root, key, 1)
    assert len(keys) == budget + 1
    monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", budget)
    above = await graph.call(root.asset_id, depth=1)
    await scenario.remove()
    without = await graph.call(root.asset_id, depth=1)
    shown = [e.id for e in above.edges]
    assert shown == [e.id for e in without.edges][: len(shown)]
    assert all(key[len(url("")) :] not in public_view(above) for key in keys)


async def test_conflicts_with_a_hidden_side(aconn: AConn) -> None:
    graph = Graph(aconn)
    graph.sources = [await new_enabled_source(aconn)]
    source = graph.sources[0]
    root, a, b = [await graph.doc(source, name) for name in ("root", "a", "b")]
    p1, p2, e1 = [await graph.doc(source, name) for name in ("p1", "p2", "e1")]
    h = await graph.doc(source, "h", hidden_hop=2)
    graph.say(root, link(root, url("a"), a))
    graph.say(a, link(a, url("b"), b))
    graph.say(a, link(a, url("p1"), p1, predicate="has_parent", n=2))
    graph.say(h, link(a, url("p2"), p2, predicate="has_parent"))  # cardinality, hop 2
    qualifier = new_canary("qual")
    graph.part.canaries.append((qualifier, 3))
    graph.say(b, link(b, "maven:example:lib", None, predicate="depends_on", qualifier="1.0"))
    graph.say(
        h, link(b, "maven:example:lib", None, predicate="depends_on", qualifier=qualifier, n=2)
    )
    graph.say(e1, link(a, url("r"), None, predicate="related_to", method="embedding"), EMBEDDING)
    graph.say(
        h, link(a, url("r"), None, predicate="related_to", method="embedding", n=3), EMBEDDING
    )
    await graph.flush()
    scenario = OnH(graph, root, h)
    await scenario.hide(a, url("p2"), 2)
    await scenario.hide_row(b, "maven:example:lib", 3)
    review = await scenario.hide_row(a, url("r"), 2)
    (confirmed,) = await graph.rows(await graph.rel(a, url("r")), e1)
    assert await store.set_review(aconn, confirmed, "confirmed")
    assert await store.set_review(aconn, review, "rejected")

    async def olga_sees_them(out1: Any) -> None:
        del out1
        full = await graph.call(root.asset_id, subject=OLGA, scope=graph.scope(subject=OLGA))
        assert {c.kind for c in full.conflicts} == {"cardinality", "qualifier", "review"}
        assert_conflicts_shown(full)

    outputs = await differential(scenario, while_on=olga_sees_them)
    assert outputs.out1.conflicts == ()
    assert {c.kind for c in outputs.ctl1.conflicts} == {"cardinality", "qualifier", "review"}
    for result in (outputs.ctl1, outputs.ctl2):
        assert_conflicts_shown(result)


def assert_conflicts_shown(result: Any) -> None:
    edges = {e.id for e in result.edges}
    rows = {r.id for e in result.edges for r in e.evidence}
    for conflict in result.conflicts:
        assert set(conflict.relationship_ids) <= edges
        assert set(conflict.evidence_ids) <= rows
