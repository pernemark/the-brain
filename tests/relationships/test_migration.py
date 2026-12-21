"""M09-2 criterion 1: the migration, its CHECKs and its delete behaviour."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.relationships.support import AConn, Doc, count, new_doc, new_revision, scalar

pytestmark = pytest.mark.anyio

REL = (
    "INSERT INTO relationships (subject_asset_id, predicate, object_key) "
    "VALUES (%s, %s, %s) RETURNING id"
)
EV = (
    "INSERT INTO relationship_evidence (relationship_id, evidence_asset_id, evidence_revision_id, "
    "anchor, method, review_status, qualifier, score) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)


async def rel(conn: AConn, doc: Doc, key: str = "url:x", predicate: str = "links_to") -> UUID:
    return UUID(str(await scalar(conn, REL, (doc.asset_id, predicate, key))))


async def evidence(
    conn: AConn,
    rel_id: UUID,
    doc: Doc,
    *,
    anchor: str = "line=1",
    method: str = "link",
    status: str = "explicit",
    qualifier: str | None = None,
    score: float | None = None,
) -> None:
    await conn.execute(
        EV, (rel_id, doc.asset_id, doc.revision_id, anchor, method, status, qualifier, score)
    )


async def refused(conn: AConn, constraint: str, query: str, params: tuple[Any, ...]) -> None:
    with pytest.raises(psycopg.errors.Error) as info:
        await conn.execute(query.encode(), params)
    assert info.value.diag.constraint_name == constraint, info.value.diag.constraint_name


def test_migration_applies_after_the_existing_ones_and_is_reported(
    empty_database_url: str,
) -> None:
    applied = upgrade(MIGRATIONS, empty_database_url)
    assert applied[-1:] == ["0009_relationships"] or "0009_relationships" in applied
    assert upgrade(MIGRATIONS, empty_database_url) == []
    with psycopg.connect(empty_database_url) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
            )
        }
    assert {"relationships", "relationship_evidence"} <= tables


async def test_each_relationship_check_refuses_one_insert(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    bad = [
        ("relationships_predicate_form", "Links_to", "url:x"),
        ("relationships_predicate_form", "", "url:x"),
        ("relationships_object_key_form", "links_to", "URL:x"),
        ("relationships_object_key_form", "links_to", "url:"),
        ("relationships_object_key_form", "links_to", "nocolon"),
        ("relationships_object_key_size", "links_to", "url:" + "x" * 2045),
    ]
    for constraint, predicate, key in bad:
        await refused(aconn, constraint, REL, (doc.asset_id, predicate, key))
    await rel(aconn, doc)
    await refused(aconn, "relationships_identity_key", REL, (doc.asset_id, "links_to", "url:x"))


async def test_each_evidence_check_refuses_one_insert(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    rel_id = await rel(aconn, doc)
    ok: dict[str, Any] = {
        "anchor": "line=1",
        "method": "link",
        "status": "explicit",
        "qualifier": None,
        "score": None,
    }
    cases: list[tuple[str, dict[str, Any]]] = [
        ("relationship_evidence_review_status_check", {"status": "other", "score": 0.5}),
        ("relationship_evidence_method_form", {"method": "Link"}),
        ("relationship_evidence_anchor_form", {"anchor": ""}),
        ("relationship_evidence_anchor_form", {"anchor": "x" * 4097}),
        ("relationship_evidence_qualifier_form", {"qualifier": ""}),
        ("relationship_evidence_qualifier_form", {"qualifier": "q" * 1025}),
        ("relationship_evidence_score_matches_status", {"score": 0.5}),
        ("relationship_evidence_score_matches_status", {"status": "candidate"}),
        ("relationship_evidence_score_range", {"status": "candidate", "score": float("nan")}),
        ("relationship_evidence_score_range", {"status": "candidate", "score": 1.5}),
        ("relationship_evidence_score_range", {"status": "candidate", "score": -0.1}),
    ]
    for constraint, change in cases:
        args = {**ok, **change}
        with pytest.raises(psycopg.errors.Error) as info:
            await evidence(aconn, rel_id, doc, **args)
        assert info.value.diag.constraint_name == constraint, (constraint, change)
    with pytest.raises(psycopg.errors.Error) as info:
        await aconn.execute(
            "INSERT INTO relationship_evidence (relationship_id, evidence_asset_id, "
            "evidence_revision_id, anchor, method, review_status, reviewed_at) "
            "VALUES (%s, %s, %s, 'line=1', 'link', 'explicit', now())",
            (rel_id, doc.asset_id, doc.revision_id),
        )
    assert info.value.diag.constraint_name == "relationship_evidence_reviewed_not_explicit"
    await evidence(aconn, rel_id, doc)
    with pytest.raises(psycopg.errors.UniqueViolation):
        await evidence(aconn, rel_id, doc)
    with pytest.raises(psycopg.errors.UniqueViolation):
        await evidence(aconn, rel_id, doc, qualifier=None)


async def test_a_null_qualifier_is_one_value_in_the_unique_key(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    rel_id = await rel(aconn, doc)
    await evidence(aconn, rel_id, doc, qualifier="1.0")
    await evidence(aconn, rel_id, doc, qualifier="2.0")
    await evidence(aconn, rel_id, doc)
    assert await count(aconn, "relationship_evidence", "relationship_id = %s", (rel_id,)) == 3


async def test_deleting_a_subject_removes_relationships_and_all_their_evidence(
    aconn: AConn, source_id: UUID
) -> None:
    subject, other = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    rel_id = await rel(aconn, subject)
    await evidence(aconn, rel_id, subject)
    await evidence(aconn, rel_id, other)
    await aconn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (subject.asset_id,)
    )
    await aconn.execute("DELETE FROM assets WHERE id = %s", (subject.asset_id,))
    assert await count(aconn, "relationships", "id = %s", (rel_id,)) == 0
    assert await count(aconn, "relationship_evidence", "relationship_id = %s", (rel_id,)) == 0


async def test_deleting_an_evidence_asset_removes_only_its_evidence(
    aconn: AConn, source_id: UUID
) -> None:
    subject, other = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    rel_id = await rel(aconn, subject)
    await evidence(aconn, rel_id, subject)
    await evidence(aconn, rel_id, other)
    await aconn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (other.asset_id,)
    )
    await aconn.execute("DELETE FROM assets WHERE id = %s", (other.asset_id,))
    assert await count(aconn, "relationships", "id = %s", (rel_id,)) == 1
    assert await count(aconn, "relationship_evidence", "relationship_id = %s", (rel_id,)) == 1


async def test_deleting_an_object_asset_unresolves_and_keeps_the_relationship(
    aconn: AConn, source_id: UUID
) -> None:
    subject, target = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    rel_id = await rel(aconn, subject)
    await aconn.execute(
        "UPDATE relationships SET object_asset_id = %s WHERE id = %s", (target.asset_id, rel_id)
    )
    await aconn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (target.asset_id,)
    )
    await aconn.execute("DELETE FROM assets WHERE id = %s", (target.asset_id,))
    assert (
        await scalar(aconn, "SELECT object_asset_id FROM relationships WHERE id = %s", (rel_id,))
        is None
    )
    assert await count(aconn, "relationships", "id = %s", (rel_id,)) == 1


async def test_a_revision_deleted_with_its_asset_history_removes_its_evidence(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    rel_id = await rel(aconn, doc)
    await evidence(aconn, rel_id, doc)
    await new_revision(aconn, doc.asset_id)
    await aconn.execute("DELETE FROM asset_revisions WHERE id = %s", (doc.revision_id,))
    assert await count(aconn, "relationship_evidence", "relationship_id = %s", (rel_id,)) == 0
