"""M09-10 criteria 3, 4, 5 and 7: permission filtering on real evidence, one answer for an
invisible root, counts and conflicts over shown data, freshness and the snapshot.

Real PostgreSQL; permission evidence through ``brain.core.catalog.evidence``. Every asset is
synthetic, and each hidden asset's title and path carry a unique marker (``HIDDEN-...``), so a
leak check is a substring search over the serialised result (every field, never the ``repr``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.api.snapshot import snapshot
from brain.core.catalog import assets
from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hit_verification import verify_hits
from brain.permissions.scope_policy import EffectiveScope
from brain.relationships import store, store_reads, traversal
from brain.relationships.claims import Claim
from brain.relationships.related_types import EMPTY, Related
from tests.relationships.support import (
    ALICE,
    EDITORS,
    FRESHNESS,
    READERS,
    TOM,
    WINDOW,
    AConn,
    CountingConnection,
    Doc,
    claim,
    delete_asset,
    grant,
    marked_doc,
    new_enabled_source,
    new_revision,
    scope_for,
    serialise,
)

pytestmark = pytest.mark.anyio
LINK = frozenset({"link"})
EMPTY_TEXT = serialise(EMPTY)


class World:
    """Sources and assets for one test. ``hidden`` collects markers that must never show."""

    def __init__(self, conn: AConn, source_id: UUID) -> None:
        self.conn, self.source_id = conn, source_id
        self.sources = [source_id]

    async def doc(self, marker: str, *principals: str, source: UUID | None = None) -> Doc:
        found = await marked_doc(self.conn, source or self.source_id, f"{marker}-{uuid4()}")
        if principals:
            await grant(self.conn, found.asset_id, *principals)
        return found

    async def say(self, evidence: Doc, *claims: Claim, methods: frozenset[str] = LINK) -> None:
        await store.record(self.conn, evidence.ref, methods, list(claims))

    async def walk(
        self,
        root: object,
        *,
        subject: Subject = ALICE,
        scope: EffectiveScope | None = None,
        conn: AConn | None = None,
        cache: DecisionCache | None = None,
        depth: int = 1,
        limit: int = 100,
        **kw: Any,
    ) -> Related:
        return await traversal.related(
            conn or self.conn,
            subject,
            scope or scope_for(subject, *self.sources),
            root,  # type: ignore[arg-type]
            predicates=None,
            depth=depth,
            limit=limit,
            freshness=FRESHNESS,
            cache=cache,
            **kw,
        )


@pytest.fixture
async def world(aconn: AConn) -> World:
    return World(aconn, await new_enabled_source(aconn))


async def marker_of(conn: AConn, asset_id: UUID) -> tuple[str, str]:
    cursor = await conn.execute("SELECT path, title FROM assets WHERE id = %s", (asset_id,))
    row = await cursor.fetchone()
    assert row is not None
    return str(row[0]), str(row[1])


async def assert_hidden(
    conn: AConn, result: Related, *docs: Doc, texts: Sequence[str] = ()
) -> None:
    text = serialise(result)
    for doc in docs:
        path, title = await marker_of(conn, doc.asset_id)
        for secret in (str(doc.asset_id), str(doc.revision_id), path, title):
            assert secret not in text
    for secret in texts:
        assert secret not in text


def url(name: str) -> str:
    return f"url:example.test/{name}"


# ---- criterion 3: permission filtering, each case with a control ----------------------------


async def test_a_an_invisible_subject(world: World) -> None:
    root, w = await world.doc("root", READERS), await world.doc("wiki", READERS)
    s = await world.doc("HIDDEN-SUBJECT", EDITORS)
    await world.say(w, claim(s.asset_id, url("KEY-HIDDEN-A"), obj=root.asset_id))
    hidden = await world.walk(root.asset_id)
    assert hidden.edges == ()
    await assert_hidden(world.conn, hidden, s, texts=["KEY-HIDDEN-A"])
    await grant(world.conn, s.asset_id, READERS)
    assert [e.subject_asset_id for e in (await world.walk(root.asset_id)).edges] == [s.asset_id]


async def test_b_an_invisible_object(world: World) -> None:
    root = await world.doc("root", READERS)
    o = await world.doc("HIDDEN-OBJECT", EDITORS)
    await world.say(
        root,
        claim(root.asset_id, url("b"), obj=o.asset_id),
        claim(root.asset_id, f"asset:{o.asset_id}", obj=o.asset_id, line=2),
    )
    hidden = await world.walk(root.asset_id)
    (edge,) = hidden.edges
    assert (edge.object_key, edge.object_asset_id) == (url("b"), None)
    assert [n.id for n in hidden.nodes] == [root.asset_id]
    await assert_hidden(world.conn, hidden, o)
    await grant(world.conn, o.asset_id, READERS)
    shown = await world.walk(root.asset_id)
    assert {(e.object_key, e.object_asset_id) for e in shown.edges} == {
        (url("b"), o.asset_id),
        (f"asset:{o.asset_id}", o.asset_id),
    }


async def test_c_the_only_evidence_asset_is_invisible(world: World) -> None:
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    w = await world.doc("HIDDEN-WIKI", EDITORS)
    await world.say(w, claim(root.asset_id, url("KEY-HIDDEN-C"), obj=a.asset_id, qualifier="QH-C"))
    hidden = await world.walk(root.asset_id)
    assert hidden.edges == ()
    assert [n.id for n in hidden.nodes] == [root.asset_id]
    await assert_hidden(world.conn, hidden, w, a, texts=["KEY-HIDDEN-C", "QH-C"])
    await grant(world.conn, w.asset_id, READERS)
    (edge,) = (await world.walk(root.asset_id)).edges
    assert edge.evidence[0].asset.id == w.asset_id


async def test_d_one_of_two_evidence_assets_is_invisible(world: World) -> None:
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    seen = await world.doc("wiki", READERS)
    unseen = await world.doc("HIDDEN-WIKI", EDITORS)
    await world.say(seen, claim(root.asset_id, url("d"), obj=a.asset_id, qualifier="1.0"))
    await world.say(
        unseen, claim(root.asset_id, url("d"), obj=a.asset_id, qualifier="QH-D", line=77)
    )
    result = await world.walk(root.asset_id)
    (edge,) = result.edges
    assert [r.asset.id for r in edge.evidence] == [seen.asset_id]
    assert result.conflicts == ()
    await assert_hidden(world.conn, result, unseen, texts=["QH-D", '"first": 77'])
    await grant(world.conn, unseen.asset_id, READERS)
    (edge,) = (await world.walk(root.asset_id)).edges
    assert {r.asset.id for r in edge.evidence} == {seen.asset_id, unseen.asset_id}


@pytest.mark.parametrize("case", ["unknown", "error", "stale", "missing"])
async def test_e_evidence_that_grants_nothing(world: World, case: str) -> None:
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    w = await world.doc("HIDDEN-WIKI")
    if case in ("unknown", "error"):
        await grant(world.conn, w.asset_id, status=case)
    elif case == "stale":
        stale = datetime.now(UTC) - timedelta(seconds=WINDOW + 1)
        await grant(world.conn, w.asset_id, READERS, read_at=stale)
    await world.say(w, claim(root.asset_id, url("KEY-HIDDEN-E"), obj=a.asset_id))
    hidden = await world.walk(root.asset_id)
    assert hidden.edges == ()
    await assert_hidden(world.conn, hidden, w, a, texts=["KEY-HIDDEN-E"])
    await grant(world.conn, w.asset_id, READERS)
    assert len((await world.walk(root.asset_id)).edges) == 1


async def test_f_an_asset_of_a_disabled_source(world: World) -> None:
    other = await new_enabled_source(world.conn, enabled=False)
    world.sources.append(other)
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    w = await world.doc("HIDDEN-WIKI", READERS, source=other)
    await world.say(w, claim(root.asset_id, url("KEY-HIDDEN-F"), obj=a.asset_id))
    hidden = await world.walk(root.asset_id)
    assert hidden.edges == ()
    await assert_hidden(world.conn, hidden, w, a, texts=["KEY-HIDDEN-F"])
    await world.conn.execute("UPDATE sources SET enabled = true WHERE id = %s", (other,))
    assert len((await world.walk(root.asset_id)).edges) == 1


async def test_g_a_source_outside_the_scope_with_public_evidence(world: World) -> None:
    other = await new_enabled_source(world.conn)
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    w = await world.doc("HIDDEN-WIKI", "public", source=other)
    await world.say(w, claim(root.asset_id, url("KEY-HIDDEN-G"), obj=a.asset_id))
    hidden = await world.walk(root.asset_id)
    assert hidden.edges == ()
    await assert_hidden(world.conn, hidden, w, a, texts=["KEY-HIDDEN-G"])
    world.sources.append(other)
    assert len((await world.walk(root.asset_id)).edges) == 1


async def test_h_an_endpoint_whose_current_revision_failed(world: World) -> None:
    root = await world.doc("root", READERS)
    o = await world.doc("HIDDEN-OBJECT", READERS)
    await world.say(root, claim(root.asset_id, url("h"), obj=o.asset_id))
    await world.conn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (o.asset_id,)
    )
    failed = await new_revision(world.conn, o.asset_id, status="failed")
    hidden = await world.walk(root.asset_id)
    (edge,) = hidden.edges
    assert edge.object_asset_id is None
    await assert_hidden(world.conn, hidden, o, texts=[str(failed)])
    await world.conn.execute(
        "UPDATE assets SET current_revision_id = %s WHERE id = %s", (o.revision_id, o.asset_id)
    )
    (edge,) = (await world.walk(root.asset_id)).edges
    assert edge.object_asset_id == o.asset_id


async def test_i_a_revocation_between_two_calls_with_one_cache(world: World) -> None:
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    w = await world.doc("HIDDEN-WIKI", READERS)
    await world.say(w, claim(root.asset_id, url("KEY-HIDDEN-I"), obj=a.asset_id))
    cache = DecisionCache(max_seconds=3600)
    assert len((await world.walk(root.asset_id, cache=cache)).edges) == 1
    await grant(world.conn, w.asset_id, EDITORS, read_at=datetime.now(UTC))
    revoked = await world.walk(root.asset_id, cache=cache)
    assert revoked.edges == ()
    await assert_hidden(world.conn, revoked, w, a, texts=["KEY-HIDDEN-I"])


async def test_j_a_deletion_between_two_calls_with_one_cache(world: World) -> None:
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    w = await world.doc("HIDDEN-WIKI", READERS)
    await world.say(w, claim(root.asset_id, url("KEY-HIDDEN-J"), obj=a.asset_id))
    cache = DecisionCache(max_seconds=3600)
    assert len((await world.walk(root.asset_id, cache=cache)).edges) == 1
    await delete_asset(world.conn, w.asset_id)
    deleted = await world.walk(root.asset_id, cache=cache)
    assert deleted.edges == ()
    await assert_hidden(world.conn, deleted, w, a, texts=["KEY-HIDDEN-J"])


# ---- criterion 4: one answer for an invisible root ------------------------------------------


async def rooted(world: World, marker: str, *principals: str, source: UUID | None = None) -> Doc:
    """A root with an edge to a visible asset, evidence on a visible wiki."""
    root = await world.doc(marker, *principals, source=source)
    a, w = await world.doc("a", READERS), await world.doc("wiki", READERS)
    await world.say(w, claim(root.asset_id, url(f"KEY-{marker}"), obj=a.asset_id))
    return root


async def test_every_invisible_root_gives_empty(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    invisible = await rooted(world, "HIDDEN-ROOT", EDITORS)
    deleted = await rooted(world, "HIDDEN-DELETED", READERS)
    await delete_asset(world.conn, deleted.asset_id)
    gone = await assets.apply_change(
        world.conn,
        assets.Change(world.source_id, f"x-{uuid4()}", "deleted", f"k-{uuid4()}", "gone.md"),
    )
    assert gone.asset_id is not None
    other = await new_enabled_source(world.conn)
    outside = await rooted(world, "HIDDEN-OUTSIDE", READERS, source=other)
    failed = await rooted(world, "HIDDEN-FAILED", READERS)
    await new_revision(world.conn, failed.asset_id, status="failed")
    reads: list[int] = []
    real = store_reads.edges

    async def spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        reads.append(len(asset_ids))
        return await real(conn, asset_ids, **kw)

    monkeypatch.setattr(store_reads, "edges", spy)
    roots: list[object] = [
        invisible.asset_id,
        deleted.asset_id,
        gone.asset_id,
        outside.asset_id,
        failed.asset_id,
        uuid4(),
        str(invisible.asset_id),
        None,
    ]
    for root in roots:
        result = await world.walk(root)
        assert result == EMPTY
        assert serialise(result) == EMPTY_TEXT
    assert reads == []
    control = await rooted(world, "root", READERS)
    assert len((await world.walk(control.asset_id)).edges) == 1
    assert reads == [1]


@pytest.mark.parametrize("pair", ["narrower", "wider", "not-a-scope"])
async def test_a_refused_pair_reads_nothing(world: World, pair: str) -> None:
    root = await rooted(world, "root", READERS)
    scope: Any = {
        "narrower": EffectiveScope(frozenset(world.sources), frozenset(), narrowed=False),
        "wider": scope_for(TOM, *world.sources),
        "not-a-scope": object(),
    }[pair]
    counting = CountingConnection(world.conn)
    result = await world.walk(root.asset_id, scope=scope, conn=cast(AConn, counting))
    assert serialise(result) == EMPTY_TEXT
    assert counting.statements == 0


async def test_the_root_check_comes_before_any_edge_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await rooted(world, "root", READERS)
    order: list[str] = []
    real_edges, real_verify = store_reads.edges, verify_hits

    async def edges_spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        order.append("edges")
        return await real_edges(conn, asset_ids, **kw)

    async def verify_spy(conn: AConn, subject: Any, scope: Any, hits: Any, **kw: Any) -> Any:
        order.append("verify")
        return await real_verify(conn, subject, scope, hits, **kw)

    monkeypatch.setattr(store_reads, "edges", edges_spy)
    monkeypatch.setattr(traversal, "verify_hits", verify_spy)
    await world.walk(root.asset_id)
    assert order[:2] == ["verify", "edges"]


async def test_a_root_that_may_not_be_seen_has_no_candidate_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    invisible = await rooted(world, "HIDDEN-ROOT", EDITORS)
    control = await rooted(world, "root", READERS)
    reads: list[list[UUID]] = []
    real = store_reads.candidates

    async def spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        reads.append(list(asset_ids))
        return await real(conn, asset_ids, **kw)

    monkeypatch.setattr(store_reads, "candidates", spy)
    assert await world.walk(invisible.asset_id) == EMPTY
    assert await world.walk(uuid4()) == EMPTY
    assert reads == []
    await world.walk(control.asset_id)
    assert reads == [[control.asset_id]]


async def test_the_root_check_comes_before_the_candidate_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await rooted(world, "root", READERS)
    order: list[str] = []
    real_candidates, real_verify = store_reads.candidates, verify_hits

    async def candidates_spy(conn: AConn, asset_ids: Sequence[UUID], **kw: Any) -> Any:
        order.append("candidates")
        return await real_candidates(conn, asset_ids, **kw)

    async def verify_spy(conn: AConn, subject: Any, scope: Any, hits: Any, **kw: Any) -> Any:
        order.append("verify")
        return await real_verify(conn, subject, scope, hits, **kw)

    monkeypatch.setattr(store_reads, "candidates", candidates_spy)
    monkeypatch.setattr(traversal, "verify_hits", verify_spy)
    await world.walk(root.asset_id)
    assert order[:2] == ["verify", "candidates"]


# ---- criterion 5: counts and conflicts leak nothing -----------------------------------------


async def test_hidden_edges_change_no_count(world: World) -> None:
    root, a = await world.doc("root", READERS), await world.doc("a", READERS)
    await world.say(root, claim(root.asset_id, url("visible"), obj=a.asset_id))
    one = serialise(await world.walk(root.asset_id, depth=2))
    hidden = [await world.doc(f"HIDDEN-OBJECT-{n}", EDITORS) for n in range(50)]
    await world.say(
        root,
        *(
            claim(
                root.asset_id, f"asset:{h.asset_id}", obj=h.asset_id, method="embedding", line=n + 1
            )
            for n, h in enumerate(hidden)
        ),
        methods=frozenset({"embedding"}),
    )
    visible = [await world.doc(f"v{n}", READERS) for n in range(50)]
    for n, v in enumerate(visible):
        paper = await world.doc(f"HIDDEN-PAPER-{n}", EDITORS)
        await world.say(paper, claim(root.asset_id, url(f"KEY-HIDDEN-{n}"), obj=v.asset_id))
    two = await world.walk(root.asset_id, depth=2)
    assert serialise(two) == one
    assert "HIDDEN-" not in serialise(two)
    seen_by_tom = await world.walk(root.asset_id, depth=2, subject=TOM, limit=200)
    assert len(seen_by_tom.edges) == 101


async def test_conflicts_with_a_hidden_side_are_not_shown(world: World) -> None:
    root = await world.doc("root", READERS)
    p1, p2 = await world.doc("p1", READERS), await world.doc("p2", READERS)
    seen, unseen = await world.doc("wiki", READERS), await world.doc("HIDDEN-WIKI", EDITORS)
    await world.say(
        seen,
        claim(root.asset_id, url("p1"), obj=p1.asset_id, predicate="has_parent"),
        claim(root.asset_id, "maven:example:lib", predicate="depends_on", qualifier="1.0", line=2),
    )
    await world.say(
        unseen,
        claim(root.asset_id, url("p2"), obj=p2.asset_id, predicate="has_parent"),
        claim(
            root.asset_id, "maven:example:lib", predicate="depends_on", qualifier="QH-2.0", line=2
        ),
    )
    alice = await world.walk(root.asset_id)
    assert alice.conflicts == ()
    assert "QH-2.0" not in serialise(alice)
    tom = await world.walk(root.asset_id, subject=TOM)
    assert {c.kind for c in tom.conflicts} == {"cardinality", "qualifier"}
    shown_edges = {e.id for e in tom.edges}
    shown_rows = {r.id for e in tom.edges for r in e.evidence}
    for conflict in tom.conflicts:
        assert set(conflict.relationship_ids) <= shown_edges
        assert set(conflict.evidence_ids) <= shown_rows


async def test_a_hidden_object_counts_by_key_in_a_cardinality_conflict(world: World) -> None:
    root, p1 = await world.doc("root", READERS), await world.doc("p1", READERS)
    p2 = await world.doc("HIDDEN-PARENT", EDITORS)
    await world.say(
        root,
        claim(root.asset_id, url("p1"), obj=p1.asset_id, predicate="has_parent"),
        claim(root.asset_id, url("p2"), obj=p2.asset_id, predicate="has_parent", line=2),
    )
    result = await world.walk(root.asset_id)
    (conflict,) = result.conflicts
    assert conflict.kind == "cardinality"
    await assert_hidden(world.conn, result, p2)


# ---- criterion 7: freshness and snapshot ----------------------------------------------------


async def test_fresh_until_is_the_earliest_end_among_the_assets_shown(world: World) -> None:
    now = datetime.now(UTC)
    times = {"root": now - timedelta(seconds=5), "a": now - timedelta(seconds=30)}
    times["wiki"] = now - timedelta(seconds=20)
    docs = {name: await world.doc(name) for name in times}
    for name, doc in docs.items():
        await grant(world.conn, doc.asset_id, READERS, read_at=times[name])
    await world.say(docs["wiki"], claim(docs["root"].asset_id, url("f"), obj=docs["a"].asset_id))
    result = await world.walk(docs["root"].asset_id)
    assert len(result.edges) == 1
    assert result.fresh_until == times["a"] + timedelta(seconds=WINDOW)
    alone = await world.doc("alone")
    await grant(world.conn, alone.asset_id, READERS, read_at=times["wiki"])
    lonely = await world.walk(alone.asset_id)
    assert lonely.fresh_until == times["wiki"] + timedelta(seconds=WINDOW)
    assert EMPTY.fresh_until is None


@pytest.fixture
async def other_conn(migrated_database_url: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


async def test_one_snapshot(world: World, other_conn: AConn) -> None:
    root, a, b = [await world.doc(n, READERS) for n in ("root", "a", "b")]
    await world.say(root, claim(root.asset_id, url("a"), obj=a.asset_id))
    async with snapshot(world.conn, statement_timeout_ms=10_000) as conn:
        first = await world.walk(root.asset_id, conn=conn)
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        await store.record(
            other_conn,
            root.ref,
            LINK,
            [
                claim(root.asset_id, url("a"), obj=a.asset_id),
                claim(root.asset_id, url("b"), obj=b.asset_id, line=2),
            ],
        )
        again = await world.walk(root.asset_id, conn=conn)
        assert serialise(again) == serialise(first)
        assert len(again.edges) == 1
        assert conn.info.transaction_status == TransactionStatus.INTRANS
    assert len((await world.walk(root.asset_id)).edges) == 2


def failing_reads(monkeypatch: pytest.MonkeyPatch, fail_on: set[int], *, sql: bool = False) -> None:
    """Make the evaluator's facts read fail on the given calls (1-based)."""
    real = evaluator._read
    calls = [0]

    async def read(conn: AConn, query: str, params: tuple[Any, ...]) -> Any:
        calls[0] += 1
        if calls[0] in fail_on:
            if sql:
                await conn.execute(b"SELECT 1 / 0")
            raise RuntimeError("injected")
        return await real(conn, query, params)

    monkeypatch.setattr(evaluator, "_read", read)


async def chain(world: World) -> tuple[Doc, Doc, Doc, Doc]:
    """root -> a (evidence on root), a -> c (evidence on a separate wiki w)."""
    root, a, c, w = [await world.doc(n, READERS) for n in ("root", "a", "HIDDEN-C", "HIDDEN-W")]
    await world.say(root, claim(root.asset_id, url("a"), obj=a.asset_id))
    await world.say(w, claim(a.asset_id, url("KEY-HIDDEN-C"), obj=c.asset_id))
    return root, a, c, w


async def test_a_failing_evaluator_read_is_not_visible(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, c, w = await chain(world)
    assert len((await world.walk(root.asset_id, depth=2)).edges) == 2
    with monkeypatch.context() as patch:
        failing_reads(patch, {1})
        assert serialise(await world.walk(root.asset_id, depth=2)) == EMPTY_TEXT
    with monkeypatch.context() as patch:
        failing_reads(patch, {3})  # root, hop 1, then the one batch of hop 2
        failed = await world.walk(root.asset_id, depth=2)
    for doc in (c, w):
        await grant(world.conn, doc.asset_id, status="unknown")
    assert serialise(failed) == serialise(await world.walk(root.asset_id, depth=2))
    assert len(failed.edges) == 1
    await assert_hidden(world.conn, failed, c, w, texts=["KEY-HIDDEN-C"])


async def test_a_sql_error_in_the_evaluator_aborts_the_snapshot(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, a, w = [await world.doc(n, READERS) for n in ("root", "a", "wiki")]
    await world.say(w, claim(root.asset_id, url("a"), obj=a.asset_id))
    failing_reads(monkeypatch, {1}, sql=True)
    async with snapshot(world.conn, statement_timeout_ms=10_000) as conn:
        # The root check is the last statement: the answer is the fail-closed one.
        assert serialise(await world.walk(root.asset_id, conn=conn)) == EMPTY_TEXT
    # Hop 1 checks a and the wiki, one hit per batch: the first batch's error aborts the
    # snapshot, and the second batch's statement fails and propagates.
    failing_reads(monkeypatch, {2}, sql=True)
    monkeypatch.setattr(traversal, "MAX_HITS", 1)
    with pytest.raises(psycopg.errors.InFailedSqlTransaction):
        async with snapshot(world.conn, statement_timeout_ms=10_000) as conn:
            await world.walk(root.asset_id, conn=conn, depth=2)


class FailingStore(CountingConnection):
    async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if "relationship_evidence" in text:
            raise psycopg.OperationalError("injected")
        return await super().execute(query, params, **options)


async def test_a_failing_store_query_propagates(world: World) -> None:
    root, *_ = await chain(world)
    with pytest.raises(psycopg.OperationalError):
        await world.walk(root.asset_id, conn=cast(AConn, FailingStore(world.conn)))


def test_reprs_hide_every_field() -> None:
    assert repr(EMPTY) == "<Related>"
