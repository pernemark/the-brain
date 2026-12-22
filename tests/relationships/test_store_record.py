"""M09-2 criterion 4: ``store.record`` on a real database."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.relationships import store
from brain.relationships.claims import RevisionRef
from brain.relationships.errors import InvalidClaim
from brain.relationships.vocabulary_policy import MAX_CLAIMS
from tests.relationships.support import (
    AConn,
    Doc,
    claim,
    count,
    delete_asset,
    new_doc,
    new_revision,
    scalar,
)

pytestmark = pytest.mark.anyio
LINK = frozenset({"link"})


async def rows_of(conn: AConn, doc: Doc) -> int:
    return await count(conn, "relationship_evidence", "evidence_asset_id = %s", (doc.asset_id,))


async def test_recording_twice_leaves_the_same_rows(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    claims = [claim(doc.asset_id, "url:a"), claim(doc.asset_id, "url:b", line=3)]
    first = await store.record(aconn, doc.ref, LINK, claims)
    ids_query = "SELECT id FROM relationship_evidence WHERE evidence_asset_id = %s ORDER BY id"
    before = await (await aconn.execute(ids_query, (doc.asset_id,))).fetchall()
    second = await store.record(aconn, doc.ref, LINK, claims)
    assert (first.status, first.added, first.removed, first.kept) == ("written", 2, 0, 0)
    assert (second.status, second.added, second.removed, second.kept) == ("written", 0, 0, 2)
    after = await (await aconn.execute(ids_query, (doc.asset_id,))).fetchall()
    assert before == after


async def test_duplicate_claims_in_one_call_are_one_row(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    done = await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id)] * 3)
    assert done.added == 1
    assert await rows_of(aconn, doc) == 1


async def test_a_new_revision_replaces_the_older_evidence(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    claims = [claim(doc.asset_id)]
    await store.record(aconn, doc.ref, LINK, claims)
    newer = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    done = await store.record(aconn, newer.ref, LINK, claims)
    assert (done.added, done.removed) == (1, 1)
    revisions = await (
        await aconn.execute(
            "SELECT evidence_revision_id FROM relationship_evidence WHERE evidence_asset_id = %s",
            (doc.asset_id,),
        )
    ).fetchall()
    assert revisions == [(newer.revision_id,)]
    assert await count(aconn, "relationships", "subject_asset_id = %s", (doc.asset_id,)) == 1


async def test_fewer_claims_remove_evidence_and_empty_relationships(
    aconn: AConn, source_id: UUID
) -> None:
    doc, other = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    shared = claim(doc.asset_id, "url:shared")
    await store.record(aconn, doc.ref, LINK, [shared, claim(doc.asset_id, "url:only")])
    await store.record(aconn, other.ref, LINK, [claim(doc.asset_id, "url:shared", line=9)])
    done = await store.record(aconn, doc.ref, LINK, [])
    assert (done.added, done.removed) == (0, 2)
    keys = await (
        await aconn.execute(
            "SELECT object_key FROM relationships WHERE subject_asset_id = %s", (doc.asset_id,)
        )
    ).fetchall()
    assert keys == [("url:shared",)]
    assert await rows_of(aconn, other) == 1
    assert await rows_of(aconn, doc) == 0


async def test_evidence_of_another_method_is_untouched(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id, "url:a")])
    await store.record(
        aconn, doc.ref, frozenset({"issue_key"}), [claim(doc.asset_id, "url:b", method="issue_key")]
    )
    await store.record(aconn, doc.ref, LINK, [])
    methods = await (
        await aconn.execute(
            "SELECT method FROM relationship_evidence WHERE evidence_asset_id = %s",
            (doc.asset_id,),
        )
    ).fetchall()
    assert ("issue_key",) in methods
    assert ("link",) not in methods
    # An older revision's evidence of the other method goes when that method is recorded again.
    newer = Doc(doc.asset_id, await new_revision(aconn, doc.asset_id))
    await store.record(aconn, newer.ref, frozenset({"issue_key"}), [])
    assert await rows_of(aconn, doc) == 0


@pytest.mark.parametrize("case", ["old", "deleted", "failed", "skipped", "unknown", "tombstone"])
async def test_a_stale_write_is_reported_and_writes_nothing(
    aconn: AConn, source_id: UUID, case: str
) -> None:
    doc = await new_doc(aconn, source_id)
    ref: RevisionRef = doc.ref
    if case == "old":
        await new_revision(aconn, doc.asset_id)
    elif case == "deleted":
        await delete_asset(aconn, doc.asset_id)
    elif case in ("failed", "skipped"):
        failed = await new_revision(aconn, doc.asset_id, status=case)
        ref = RevisionRef(doc.asset_id, failed)
    elif case == "unknown":
        ref = RevisionRef(uuid4(), uuid4())
    else:
        await aconn.execute(
            "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (doc.asset_id,)
        )
    before = await count(aconn, "relationships")
    done = await store.record(aconn, ref, LINK, [claim(doc.asset_id)])
    assert done.status == "stale"
    assert (done.added, done.removed, done.kept) == (0, 0, 0)
    assert await count(aconn, "relationships") == before
    assert await rows_of(aconn, doc) == 0


async def test_a_stale_write_keeps_existing_evidence(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id)])
    await delete_asset(aconn, doc.asset_id)
    assert (await store.record(aconn, doc.ref, LINK, [])).status == "stale"
    assert await rows_of(aconn, doc) == 1


async def test_refused_arguments_write_nothing(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    good = claim(doc.asset_id)
    cases: list[tuple[object, object, object]] = [
        (doc.ref, LINK, [claim(doc.asset_id, method="issue_key")]),
        (doc.ref, frozenset(), [good]),
        (doc.ref, frozenset({"nope"}), [good]),
        (doc.ref, {"link"}, [good]),
        (doc.ref, LINK, iter([good])),
        (doc.ref, LINK, (c for c in [good])),
        (doc.ref, LINK, [good, "x"]),
        (doc.ref, LINK, [good] * (MAX_CLAIMS + 1)),
        ("ref", LINK, [good]),
        (
            doc.ref,
            LINK,
            [claim(doc.asset_id, obj=uuid4()), claim(doc.asset_id, obj=uuid4(), line=2)],
        ),
    ]
    for ref, methods, claims in cases:
        with pytest.raises(InvalidClaim):
            await store.record(aconn, ref, methods, claims)  # type: ignore[arg-type]
    assert await count(aconn, "relationships", "subject_asset_id = %s", (doc.asset_id,)) == 0


async def test_max_claims_exactly_is_accepted_up_to_the_limit(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    done = await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id, "url:a")] * MAX_CLAIMS)
    assert done.added == 1


async def test_a_claim_naming_a_missing_asset_is_refused(aconn: AConn, source_id: UUID) -> None:
    doc = await new_doc(aconn, source_id)
    for bad in (claim(uuid4()), claim(doc.asset_id, obj=uuid4())):
        with pytest.raises(InvalidClaim):
            await store.record(aconn, doc.ref, LINK, [bad])
    assert await rows_of(aconn, doc) == 0
    assert await count(aconn, "relationships", "subject_asset_id = %s", (doc.asset_id,)) == 0


async def test_the_resolved_object_is_set_and_a_none_keeps_it(
    aconn: AConn, source_id: UUID
) -> None:
    doc, target = await new_doc(aconn, source_id), await new_doc(aconn, source_id)
    await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id, obj=target.asset_id)])
    await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id, line=4)])
    stored = await scalar(
        aconn,
        "SELECT object_asset_id FROM relationships WHERE subject_asset_id = %s",
        (doc.asset_id,),
    )
    assert stored == target.asset_id


async def test_record_inside_a_callers_transaction_rolls_back_with_it(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)

    async def attempt() -> None:
        async with aconn.transaction():
            await store.record(aconn, doc.ref, LINK, [claim(doc.asset_id)])
            raise RuntimeError

    with pytest.raises(RuntimeError):
        await attempt()
    assert await rows_of(aconn, doc) == 0


async def test_a_claim_recorded_again_takes_the_new_score_and_keeps_its_review(
    aconn: AConn, source_id: UUID
) -> None:
    doc = await new_doc(aconn, source_id)
    methods = frozenset({"co_reference"})
    await store.record(
        aconn, doc.ref, methods, [claim(doc.asset_id, method="co_reference", score=0.5)]
    )
    evidence = await scalar(
        aconn, "SELECT id FROM relationship_evidence WHERE evidence_asset_id = %s", (doc.asset_id,)
    )
    await store.set_review(aconn, evidence, "rejected")
    done = await store.record(
        aconn, doc.ref, methods, [claim(doc.asset_id, method="co_reference", score=0.75)]
    )
    assert (done.added, done.removed, done.kept) == (0, 0, 1)
    row = await (
        await aconn.execute(
            "SELECT id, score, review_status FROM relationship_evidence "
            "WHERE evidence_asset_id = %s",
            (doc.asset_id,),
        )
    ).fetchone()
    assert row == (evidence, 0.75, "rejected")
