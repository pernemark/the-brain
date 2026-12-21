"""M09-2 criteria 6 and 7: review status and the resolution helper."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.extraction.anchors import LineAnchor
from brain.relationships import store
from brain.relationships.claims import Claim
from brain.relationships.errors import InvalidClaim
from tests.relationships.support import AConn, Doc, claim, count, new_doc, new_revision, scalar

pytestmark = pytest.mark.anyio
EMB = frozenset({"embedding"})


async def status_of(conn: AConn, doc: Doc) -> list[str]:
    cursor = await conn.execute(
        "SELECT review_status FROM relationship_evidence WHERE evidence_asset_id = %s "
        "ORDER BY anchor",
        (doc.asset_id,),
    )
    return [row[0] for row in await cursor.fetchall()]


async def evidence_id(conn: AConn, doc: Doc) -> UUID:
    return UUID(
        str(
            await scalar(
                conn,
                "SELECT id FROM relationship_evidence WHERE evidence_asset_id = %s",
                (doc.asset_id,),
            )
        )
    )


def inferred(subject: UUID, key: str = "asset:a", line: int = 1) -> Claim:
    return claim(subject, key, method="embedding", line=line, predicate="related_to", score=0.7)


async def test_inferred_evidence_starts_as_a_candidate_and_explicit_stays_explicit(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, EMB, [inferred(doc.asset_id)])
    await store.record(aconn, doc.ref, frozenset({"link"}), [claim(doc.asset_id, line=2)])
    assert sorted(await status_of(aconn, doc)) == ["candidate", "explicit"]


async def test_each_transition(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, EMB, [inferred(doc.asset_id)])
    evidence = await evidence_id(aconn, doc)
    for status in ("confirmed", "rejected", "candidate", "confirmed"):
        assert await store.set_review(aconn, evidence, status) is True
        assert await status_of(aconn, doc) == [status]


async def test_review_refusals_and_unknown_id(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, frozenset({"link"}), [claim(doc.asset_id)])
    explicit = await evidence_id(aconn, doc)
    for status in ("explicit", "confirmed", "other"):
        with pytest.raises(InvalidClaim):
            await store.set_review(aconn, explicit, status)
    assert await status_of(aconn, doc) == ["explicit"]
    with pytest.raises(InvalidClaim):
        await store.set_review(aconn, uuid4(), "explicit")
    with pytest.raises(InvalidClaim):
        await store.set_review(aconn, str(explicit), "confirmed")  # type: ignore[arg-type]
    assert await store.set_review(aconn, uuid4(), "confirmed") is False


async def test_a_review_carries_over_a_new_revision_with_a_moved_anchor(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, EMB, [inferred(doc.asset_id, line=1)])
    await store.set_review(aconn, await evidence_id(aconn, doc), "rejected")
    newer = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    await store.record(aconn, newer.ref, EMB, [inferred(doc.asset_id, line=7)])
    assert await status_of(aconn, doc) == ["rejected"]
    later = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    await store.record(aconn, later.ref, EMB, [inferred(doc.asset_id, line=9)])
    assert await status_of(aconn, doc) == ["rejected"]


async def test_the_latest_review_wins_and_a_candidate_review_clears_it(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(
        aconn, doc.ref, EMB, [inferred(doc.asset_id, line=1), inferred(doc.asset_id, line=2)]
    )
    first, second = [
        UUID(str(r[0]))
        for r in await (
            await aconn.execute(
                "SELECT id FROM relationship_evidence WHERE evidence_asset_id = %s ORDER BY anchor",
                (doc.asset_id,),
            )
        ).fetchall()
    ]
    await store.set_review(aconn, first, "rejected")
    await store.set_review(aconn, second, "confirmed")
    newer = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    await store.record(aconn, newer.ref, EMB, [inferred(doc.asset_id, line=5)])
    assert await status_of(aconn, doc) == ["confirmed"]
    await store.set_review(aconn, await evidence_id(aconn, doc), "candidate")
    last = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    await store.record(aconn, last.ref, EMB, [inferred(doc.asset_id, line=6)])
    assert await status_of(aconn, doc) == ["candidate"]


async def test_a_review_on_one_evidence_asset_does_not_carry_to_another(
    aconn: AConn, source_id: UUID
) -> None:
    one, two = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    subject = one.asset_id
    await store.record(aconn, one.ref, EMB, [inferred(subject)])
    await store.set_review(aconn, await evidence_id(aconn, one), "rejected")
    await store.record(aconn, two.ref, EMB, [inferred(subject)])
    assert await status_of(aconn, two) == ["candidate"]


async def test_a_review_of_another_relationship_does_not_carry(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, EMB, [inferred(doc.asset_id, "asset:a")])
    await store.set_review(aconn, await evidence_id(aconn, doc), "rejected")
    newer = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    await store.record(aconn, newer.ref, EMB, [inferred(doc.asset_id, "asset:b")])
    assert await status_of(aconn, doc) == ["candidate"]


async def test_resolve_sets_and_clears_every_relationship_with_the_key(
    aconn: AConn, source_id: UUID
) -> None:
    one = await new_doc(aconn, source_id)
    two = await new_doc(aconn, source_id)
    target = await new_doc(aconn, source_id)
    key = f"url:example.test/{uuid4()}"
    await store.record(aconn, one.ref, frozenset({"link"}), [claim(one.asset_id, key)])
    await store.record(aconn, two.ref, frozenset({"link"}), [claim(two.asset_id, key)])
    assert await store.resolve(aconn, key, target.asset_id) == 2
    assert (
        await count(
            aconn,
            "relationships",
            "object_key = %s AND object_asset_id = %s",
            (key, target.asset_id),
        )
        == 2
    )
    assert await store.resolve(aconn, key, None) == 2
    assert (
        await count(aconn, "relationships", "object_key = %s AND object_asset_id IS NULL", (key,))
        == 2
    )
    assert await store.resolve(aconn, f"url:none/{uuid4()}", None) == 0


async def test_resolve_refusals(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    key = f"url:example.test/{uuid4()}"
    await store.record(aconn, doc.ref, frozenset({"link"}), [claim(doc.asset_id, key)])
    for bad_key in ("", "URL:x", "url:", key.encode()):
        with pytest.raises(InvalidClaim):
            await store.resolve(aconn, bad_key, None)  # type: ignore[arg-type]
    with pytest.raises(InvalidClaim):
        await store.resolve(aconn, key, uuid4())
    with pytest.raises(InvalidClaim):
        await store.resolve(aconn, key, str(uuid4()))  # type: ignore[arg-type]
    assert (
        await count(aconn, "relationships", "object_key = %s AND object_asset_id IS NULL", (key,))
        == 1
    )


def test_an_inferred_claim_needs_a_score_through_the_claim_type() -> None:
    with pytest.raises(InvalidClaim):
        Claim(uuid4(), "related_to", "asset:a", None, LineAnchor(1, 1), "embedding")
