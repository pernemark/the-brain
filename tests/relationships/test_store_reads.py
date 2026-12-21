"""M09-2 criterion 8: reads filter what standing rule 2 requires, each with a control."""

from __future__ import annotations

from uuid import UUID

import psycopg
import pytest

from brain.extraction.anchors import LineAnchor
from brain.relationships import store, store_reads
from brain.relationships.claims import Edges
from brain.relationships.errors import InvalidClaim
from tests.relationships.support import AConn, Doc, claim, delete_asset, new_doc, new_revision

pytestmark = pytest.mark.anyio
LINK = frozenset({"link"})
EMB = frozenset({"embedding"})


async def out(conn: AConn, *docs: Doc, **kw: object) -> Edges:
    return await store_reads.edges(conn, [d.asset_id for d in docs], direction="out", **kw)  # type: ignore[arg-type]


async def test_the_basic_edge_and_its_evidence(aconn: AConn, source_id: UUID) -> None:
    subject, wiki, target = [await new_doc(aconn, source_id) for _ in range(3)]
    await store.record(
        aconn, wiki.ref, LINK, [claim(subject.asset_id, obj=target.asset_id, qualifier="1.2")]
    )
    result = await out(aconn, subject)
    assert result.truncated is False
    (edge,) = result.edges
    assert (edge.subject_asset_id, edge.predicate, edge.object_asset_id) == (
        subject.asset_id,
        "links_to",
        target.asset_id,
    )
    (row,) = edge.evidence
    assert (row.evidence_asset_id, row.evidence_revision_id) == (wiki.asset_id, wiki.revision_id)
    assert row.anchor == LineAnchor(1, 1)
    assert (row.method, row.review_status, row.qualifier, row.score) == (
        "link",
        "explicit",
        "1.2",
        None,
    )
    incoming = await store_reads.edges(aconn, [target.asset_id], direction="in")
    assert [e.id for e in incoming.edges] == [edge.id]
    both = await store_reads.edges(aconn, [subject.asset_id, target.asset_id], direction="both")
    assert [e.id for e in both.edges] == [edge.id]
    assert (await out(aconn, target)).edges == ()


async def test_a_deleted_subject_hides_the_edge(aconn: AConn, source_id: UUID) -> None:
    subject, wiki = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await store.record(aconn, wiki.ref, LINK, [claim(subject.asset_id)])
    assert len((await out(aconn, subject)).edges) == 1
    await delete_asset(aconn, subject.asset_id)
    assert (await out(aconn, subject)).edges == ()
    await aconn.execute("UPDATE assets SET deleted_at = NULL WHERE id = %s", (subject.asset_id,))
    assert len((await out(aconn, subject)).edges) == 1


async def test_a_deleted_object(aconn: AConn, source_id: UUID) -> None:
    subject, target = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await store.record(aconn, subject.ref, LINK, [claim(subject.asset_id, obj=target.asset_id)])
    assert len((await store_reads.edges(aconn, [target.asset_id], direction="in")).edges) == 1
    await delete_asset(aconn, target.asset_id)
    assert (await store_reads.edges(aconn, [target.asset_id], direction="in")).edges == ()
    (edge,) = (await out(aconn, subject)).edges
    assert edge.object_asset_id is None
    both = await store_reads.edges(aconn, [target.asset_id], direction="both")
    assert both.edges == ()
    await aconn.execute("UPDATE assets SET deleted_at = NULL WHERE id = %s", (target.asset_id,))
    assert (await out(aconn, subject)).edges[0].object_asset_id == target.asset_id


async def test_a_deleted_evidence_asset_hides_its_evidence(aconn: AConn, source_id: UUID) -> None:
    subject, wiki, other = [await new_doc(aconn, source_id) for _ in range(3)]
    await store.record(aconn, wiki.ref, LINK, [claim(subject.asset_id)])
    assert len((await out(aconn, subject)).edges) == 1
    await delete_asset(aconn, wiki.asset_id)
    assert (await out(aconn, subject)).edges == ()
    await store.record(aconn, other.ref, LINK, [claim(subject.asset_id, line=5)])
    (edge,) = (await out(aconn, subject)).edges
    assert [r.evidence_asset_id for r in edge.evidence] == [other.asset_id]
    await aconn.execute("UPDATE assets SET deleted_at = NULL WHERE id = %s", (wiki.asset_id,))
    assert len((await out(aconn, subject)).edges[0].evidence) == 2


async def test_a_tombstone_evidence_asset_hides_its_evidence(aconn: AConn, source_id: UUID) -> None:
    subject, wiki = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await store.record(aconn, wiki.ref, LINK, [claim(subject.asset_id)])
    await aconn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (wiki.asset_id,)
    )
    assert (await out(aconn, subject)).edges == ()
    await aconn.execute(
        "UPDATE assets SET current_revision_id = %s WHERE id = %s",
        (wiki.revision_id, wiki.asset_id),
    )
    assert len((await out(aconn, subject)).edges) == 1


async def test_evidence_on_a_non_current_revision_is_hidden(aconn: AConn, source_id: UUID) -> None:
    subject, wiki = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await store.record(aconn, wiki.ref, LINK, [claim(subject.asset_id)])
    await new_revision(aconn, wiki.asset_id)
    assert (await out(aconn, subject)).edges == ()
    await aconn.execute(
        "UPDATE assets SET current_revision_id = %s WHERE id = %s",
        (wiki.revision_id, wiki.asset_id),
    )
    assert len((await out(aconn, subject)).edges) == 1


async def test_a_current_revision_that_failed_hides_its_evidence(
    aconn: AConn, source_id: UUID
) -> None:
    subject, wiki = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await store.record(aconn, wiki.ref, LINK, [claim(subject.asset_id)])
    await new_revision(aconn, wiki.asset_id, status="failed")
    assert (await out(aconn, subject)).edges == ()
    await aconn.execute(
        "UPDATE assets SET current_revision_id = %s WHERE id = %s",
        (wiki.revision_id, wiki.asset_id),
    )
    assert len((await out(aconn, subject)).edges) == 1


async def test_rejected_evidence(aconn: AConn, source_id: UUID) -> None:
    subject = await new_doc(aconn, source_id)
    found = claim(subject.asset_id, "asset:x", method="embedding", predicate="related_to")
    await store.record(aconn, subject.ref, EMB, [found])
    evidence = (await out(aconn, subject)).edges[0].evidence[0].id
    await store.set_review(aconn, evidence, "rejected")
    assert (await out(aconn, subject)).edges == ()
    (edge,) = (await out(aconn, subject, include_rejected=True)).edges
    assert edge.evidence[0].review_status == "rejected"
    await store.record(
        aconn, subject.ref, LINK, [claim(subject.asset_id, "asset:x", predicate="related_to")]
    )
    (edge,) = (await out(aconn, subject)).edges
    assert [r.method for r in edge.evidence] == ["link"]


async def test_predicate_filter(aconn: AConn, source_id: UUID) -> None:
    subject = await new_doc(aconn, source_id)
    await store.record(
        aconn,
        subject.ref,
        LINK,
        [claim(subject.asset_id, "url:a"), claim(subject.asset_id, "url:b", predicate="uses")],
    )
    assert len((await out(aconn, subject)).edges) == 2
    only = await out(aconn, subject, predicates=frozenset({"uses"}))
    assert [e.predicate for e in only.edges] == ["uses"]
    assert (await out(aconn, subject, predicates=frozenset())).edges == ()


async def test_limit_and_truncated_and_order(aconn: AConn, source_id: UUID) -> None:
    subject = await new_doc(aconn, source_id)
    keys = [f"url:{c}" for c in "dbca"]
    await store.record(aconn, subject.ref, LINK, [claim(subject.asset_id, k) for k in keys])
    everything = await out(aconn, subject)
    assert [e.object_key for e in everything.edges] == ["url:a", "url:b", "url:c", "url:d"]
    assert everything.truncated is False
    two = await out(aconn, subject, limit=2)
    assert [e.object_key for e in two.edges] == ["url:a", "url:b"]
    assert two.truncated is True
    exact = await out(aconn, subject, limit=4)
    assert exact.truncated is False
    assert len(exact.edges) == 4


async def test_evidence_order_is_deterministic(aconn: AConn, source_id: UUID) -> None:
    subject = await new_doc(aconn, source_id)
    await store.record(
        aconn, subject.ref, LINK, [claim(subject.asset_id, line=n) for n in (9, 3, 5)]
    )
    (edge,) = (await out(aconn, subject)).edges
    assert [r.anchor for r in edge.evidence] == [LineAnchor(n, n) for n in (3, 5, 9)]
    again = (await out(aconn, subject)).edges[0]
    assert again == edge


async def test_a_repeatable_read_snapshot_does_not_see_a_later_commit(
    aconn: AConn, source_id: UUID, migrated_database_url: str
) -> None:
    subject = await new_doc(aconn, source_id)
    async with await psycopg.AsyncConnection.connect(migrated_database_url) as reader:
        await reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        assert (await out(reader, subject)).edges == ()
        await store.record(aconn, subject.ref, LINK, [claim(subject.asset_id)])
        assert (await out(reader, subject)).edges == ()
        await reader.rollback()
        assert len((await out(reader, subject)).edges) == 1


async def test_refused_arguments(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    ids = [doc.asset_id]
    bad: list[dict[str, object]] = [
        {"direction": "up"},
        {"direction": "out", "limit": 0},
        {"direction": "out", "limit": 10_001},
        {"direction": "out", "limit": True},
        {"direction": "out", "predicates": {"links_to"}},
        {"direction": "out", "predicates": frozenset({"nope"})},
    ]
    for kw in bad:
        with pytest.raises(InvalidClaim):
            await store_reads.edges(aconn, ids, **kw)  # type: ignore[arg-type]
    with pytest.raises(InvalidClaim):
        await store_reads.edges(aconn, ["x"], direction="out")  # type: ignore[list-item]
    with pytest.raises(InvalidClaim):
        await store_reads.edges(aconn, iter(ids), direction="out")  # type: ignore[arg-type]
    assert (await store_reads.edges(aconn, [], direction="out")).edges == ()
