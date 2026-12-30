"""``docs/work/M10-21.md`` criteria 3 and 7: with the set read the walk gives what it gives
without it, and does none of the work of a hidden asset. SYNTHETIC graphs with fixed seeds."""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from brain.permissions import hidden_assets
from brain.relationships import store_reads, traversal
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
    delete_asset,
    grant,
    new_enabled_source,
    new_revision,
    scope_for,
    serialise,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("set_read_on")]

OTHERS = "github:team/others"
# Why an asset is hidden, or that it is not; every second asset of a graph is visible.
KINDS = ("other-group", "no-evidence", "unknown", "stale", "deleted", "failed", "disabled")


async def conditioned(conn: AConn, sources: tuple[UUID, UUID], kind: str) -> Doc:
    """An asset of one condition; ``sources`` are the enabled one and a disabled one."""
    (doc,) = await bulk_docs(conn, sources[kind == "disabled"], 1, f"doc-{kind}")
    old = datetime.now(UTC) - timedelta(days=4000)
    if kind == "other-group":
        await grant(conn, doc.asset_id, OTHERS)
    elif kind == "unknown":
        await grant(conn, doc.asset_id, status="unknown")
    elif kind == "stale":
        await grant(conn, doc.asset_id, READERS, read_at=old)
    elif kind != "no-evidence":
        await grant(conn, doc.asset_id, READERS)
    if kind == "deleted":
        await delete_asset(conn, doc.asset_id)
    elif kind == "failed":
        await new_revision(conn, doc.asset_id, status="failed")
    return doc


async def walk(conn: AConn, source: UUID, disabled: UUID, root: UUID, depth: int) -> Related:
    return await traversal.related(
        conn,
        ALICE,
        scope_for(ALICE, source, disabled),
        root,
        predicates=None,
        depth=depth,
        limit=100,
        freshness=FRESHNESS,
    )


async def everything(*args: Any, **kw: Any) -> frozenset[UUID]:
    assets: bytes = args[3]
    return frozenset(UUID(bytes=assets[at : at + 16]) for at in range(0, len(assets), 16))


def without_bound(result: Related) -> str:
    """The result but for ``fresh_until``, which the set read may only raise (never past the
    exact minimum, ``test_fresh_until.py``)."""
    return serialise(dataclasses.replace(result, fresh_until=None))


async def disabled_source(conn: AConn) -> UUID:
    source = await new_enabled_source(conn)
    await conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (source,))
    return source


@pytest.mark.parametrize("seed", range(6))
async def test_random_graphs_give_the_same_with_and_without_it(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    rng = random.Random(seed)
    source, off_source = await new_enabled_source(aconn), await disabled_source(aconn)
    kinds = [*("visible",) * 7, *KINDS]
    rng.shuffle(kinds)
    docs = [await conditioned(aconn, (source, off_source), kind) for kind in kinds]
    edges = []
    for n in range(45):
        subject, target = rng.sample(docs, 2)
        proof = rng.sample(docs, rng.choice((1, 1, 2)))
        obj = None if rng.random() < 0.15 else target.asset_id
        key = f"url:https://example.test/r/{n:03}"
        edges.append(BulkEdge(subject.asset_id, key, obj, proof))
    await bulk_edges(aconn, edges)
    roots = [d.asset_id for d, kind in zip(docs, kinds, strict=True) if kind == "visible"]
    shown = 0
    for budget in (traversal.CANDIDATE_BUDGET, rng.randint(1, 6), rng.randint(7, 25)):
        monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", budget)
        for root in [*roots, docs[0].asset_id]:
            for depth in (1, 2, 3):
                got = await walk(aconn, source, off_source, root, depth)
                with monkeypatch.context() as patch:
                    patch.setattr(traversal, "not_hidden", everything)
                    plain = await walk(aconn, source, off_source, root, depth)
                assert without_bound(got) == without_bound(plain)
                if got.fresh_until is not None:
                    assert plain.fresh_until is not None
                    assert got.fresh_until >= plain.fresh_until
                shown += len(got.edges)
    assert shown > 0


async def test_a_budget_that_ends_within_hidden_edges(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await new_enabled_source(aconn)
    both = (source, source)
    root, a, b = [await conditioned(aconn, both, "visible") for _ in range(3)]
    hidden = [await conditioned(aconn, both, "other-group") for _ in range(4)]
    keys = [(1, a), *((n, h) for n, h in enumerate(hidden, 2)), (9, b)]
    await bulk_edges(
        aconn,
        [
            BulkEdge(root.asset_id, f"url:https://example.test/{n}", d.asset_id, [d])
            for n, d in keys
        ],
    )
    for budget, edges in ((2, 1), (3, 1), (5, 1), (6, 2)):
        monkeypatch.setattr(traversal, "CANDIDATE_BUDGET", budget)
        got = await walk(aconn, source, source, root.asset_id, 1)
        assert len(got.edges) == edges, budget


@pytest.mark.parametrize("lists", ["one shared", "one each"])
async def test_five_hundred_hidden_relationships_make_no_object_and_no_statement(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch, lists: str
) -> None:
    source = await new_enabled_source(aconn)
    root, v = [await conditioned(aconn, (source, source), "visible") for _ in range(2)]
    # One hidden asset from the start: the object of an edge that is shown.
    (behind,) = await bulk_docs(aconn, source, 1, "BEHIND")
    await grant(aconn, behind.asset_id, OTHERS if lists == "one shared" else "github:team/behind")
    await bulk_edges(
        aconn,
        [
            BulkEdge(root.asset_id, "url:https://example.test/shown", v.asset_id, [root]),
            BulkEdge(root.asset_id, "url:https://example.test/behind", behind.asset_id, [root]),
        ],
    )
    made: list[UUID] = []
    verified: list[UUID] = []
    real_edge, real_row = vars(store_reads)["Edge"], vars(store_reads)["EvidenceRow"]
    real_verify = vars(traversal)["verify_hits"]

    def edge(*args: Any) -> Any:
        made.extend(i for i in (args[1], args[4]) if i is not None)
        return real_edge(*args)

    def row(*args: Any) -> Any:
        made.append(args[2])
        return real_row(*args)

    async def verify(conn: AConn, subject: Any, scope: Any, hits: Sequence[Any], **kw: Any) -> Any:
        verified.extend(hit.asset_id for hit in hits)
        return await real_verify(conn, subject, scope, hits, **kw)

    monkeypatch.setattr(store_reads, "Edge", edge)
    monkeypatch.setattr(store_reads, "EvidenceRow", row)
    monkeypatch.setattr(traversal, "verify_hits", verify)

    decided: list[None] = []
    policy = vars(hidden_assets)["permission_policy"]

    def decide(*args: Any, **kw: Any) -> Any:
        decided.append(None)
        return policy.decide(*args, **kw)

    monkeypatch.setattr(hidden_assets, "permission_policy", SimpleNamespace(decide=decide))

    async def measured() -> tuple[str, int, int]:
        made.clear()
        verified.clear()
        decided.clear()
        counting = CountingConnection(aconn)
        result = await walk(counting, source, source, root.asset_id, 3)  # type: ignore[arg-type]
        return without_bound(result), counting.statements, len(decided)

    without = await measured()
    hidden = await bulk_docs(aconn, source, 500, "HIDDEN")
    for n, doc in enumerate(hidden):
        own = [f"github:team/own-{n}-{k}" for k in range(3)]
        await grant(aconn, doc.asset_id, *([OTHERS] if lists == "one shared" else own))
    await bulk_edges(
        aconn,
        [
            BulkEdge(h.asset_id, f"url:https://example.test/h/{n}", root.asset_id, [h])
            for n, h in enumerate(hidden)
        ],
    )
    assert await measured() == without
    assert set(made) == {root.asset_id, v.asset_id}
    assert set(verified) == {root.asset_id, v.asset_id}
