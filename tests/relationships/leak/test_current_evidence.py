"""M09-11 criterion 3 (carry-over (a)): ``store_reads.edges`` returns current evidence only.

``traversal._Walk.check`` relies on this: it verifies each evidence asset at the evidence row's
own revision and does not check an asset twice in one call of ``related``, so a row at another
revision of an asset already checked would never be compared with the asset's current revision
by the walk itself. Real PostgreSQL; SYNTHETIC assets and keys. The same pin holds over the whole
matrix (the spy in ``test_matrix.py``).
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets
from brain.extraction.anchor_calc import anchor_text
from brain.relationships import store_reads
from tests.relationships.leak.graph_corpus import Graph, line, link, url
from tests.relationships.support import AConn, Doc, new_enabled_source, new_revision, scalar

pytestmark = pytest.mark.anyio


async def _tombstone_with_evidence(graph: Graph, source: UUID, subject: Doc) -> UUID:
    """A tombstone (``apply_change`` ``deleted`` for an asset never seen) that nonetheless holds a
    ``fetched`` current revision and one evidence row, written in test SQL."""
    gone = await assets.apply_change(
        graph.conn,
        assets.Change(source, f"synthetic-{uuid4()}", "deleted", f"k-{uuid4()}", "gone.md"),
    )
    assert gone.asset_id is not None
    revision = await new_revision(graph.conn, gone.asset_id)
    rel = await graph.rel(subject, url("current/tomb"))
    await graph.conn.execute(
        "INSERT INTO relationship_evidence (relationship_id, evidence_asset_id, "
        "evidence_revision_id, anchor, method, review_status) "
        "VALUES (%s, %s, %s, %s, 'link', 'explicit')",
        (rel, gone.asset_id, revision, anchor_text(line(9))),
    )
    return gone.asset_id


async def test_store_reads_return_current_evidence_only(aconn: AConn) -> None:
    graph = Graph(aconn)
    source = await new_enabled_source(aconn)
    subject = await graph.doc(source, "subject")
    good = await graph.doc(source, "good")
    bad = {
        name: await graph.doc(source, name)
        for name in ("older", "deleted", "catalog", "failed", "skipped")
    }
    # One edge per bad case with only that evidence, and one shared edge with good evidence too.
    for name, on in bad.items():
        graph.say(on, link(subject, url(f"current/{name}"), None, n=1))
        graph.say(on, link(subject, url("current/shared"), None, n=2))
    graph.say(good, link(subject, url("current/shared"), None, n=3))
    graph.say(subject, link(subject, url("current/tomb"), None, n=4))
    await graph.flush()
    tomb = await _tombstone_with_evidence(graph, source, subject)
    await new_revision(aconn, bad["older"].asset_id)  # the row stays at the older revision
    await aconn.execute(
        "UPDATE assets SET deleted_at = now() WHERE id = %s", (bad["deleted"].asset_id,)
    )
    applied = await assets.apply_change(
        aconn,
        assets.Change(source, await _external_id(aconn, bad["catalog"]), "deleted", f"k-{uuid4()}"),
    )
    assert applied.kind == "deleted"
    await new_revision(aconn, bad["failed"].asset_id, status="failed")
    await new_revision(aconn, bad["skipped"].asset_id, status="skipped")

    read = await store_reads.edges(aconn, [subject.asset_id], direction="out")
    keys = {edge.object_key: edge for edge in read.edges}
    assert set(keys) == {url("current/shared"), url("current/tomb")}
    (row,) = keys[url("current/shared")].evidence
    assert (row.evidence_asset_id, row.evidence_revision_id) == (good.asset_id, good.revision_id)
    assert [r.evidence_asset_id for r in keys[url("current/tomb")].evidence] == [subject.asset_id]
    returned = {r.evidence_asset_id for edge in read.edges for r in edge.evidence}
    assert returned.isdisjoint({tomb, *(doc.asset_id for doc in bad.values())})


async def _external_id(conn: AConn, doc: Doc) -> str:
    return str(await scalar(conn, "SELECT external_id FROM assets WHERE id = %s", (doc.asset_id,)))
