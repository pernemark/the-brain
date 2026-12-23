"""Writes of the relationship store: ``record``, ``set_review`` and ``resolve`` (M09-2).

Every public write runs in its own transaction (a savepoint inside the caller's). Nothing here
reads or decides permissions, and nothing holds content text. Lock order: the evidence asset's
row, then relationship rows in ascending id order; a lock or serialisation failure is retried at
most :data:`MAX_ATTEMPTS` times, then :class:`StoreBusy`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

import psycopg

from brain.core.exact_types import is_exactly
from brain.extraction.anchor_calc import anchor_text
from brain.relationships import store_rows as rows
from brain.relationships import vocabulary_policy as vocab
from brain.relationships.claims import Claim, Recorded, RevisionRef
from brain.relationships.errors import InvalidClaim, StoreBusy
from brain.relationships.store_rows import MAX_ATTEMPTS, AConn, ClaimKey, RelKey

RETRYABLE = (
    psycopg.errors.SerializationFailure,
    psycopg.errors.DeadlockDetected,
    psycopg.errors.LockNotAvailable,
)


def _validated(
    revision: object, methods: object, claims: object
) -> tuple[RevisionRef, frozenset[str], list[Claim]]:
    if type(revision) is not RevisionRef:
        raise InvalidClaim("the revision must be a RevisionRef")
    if type(methods) is not frozenset or not methods or not all(map(vocab.is_method, methods)):
        raise InvalidClaim("the methods must be a non-empty frozenset of known methods")
    if type(claims) is tuple or type(claims) is list:
        items: Sequence[object] = claims
    else:
        raise InvalidClaim("the claims must be a tuple or list")
    if len(items) > vocab.MAX_CLAIMS:
        raise InvalidClaim("there are more claims than MAX_CLAIMS")
    unique: dict[tuple[object, ...], Claim] = {}
    objects: dict[RelKey, UUID] = {}
    for claim in items:
        if type(claim) is not Claim or claim.method not in methods:
            raise InvalidClaim("every claim must be a Claim of one of the given methods")
        rel = (claim.subject_asset_id, claim.predicate, claim.object_key)
        wanted = claim.object_asset_id
        if wanted is not None and objects.setdefault(rel, wanted) != wanted:
            raise InvalidClaim("claims name two object assets for one relationship")
        unique[(*rel, claim.method, anchor_text(claim.anchor), claim.qualifier)] = claim
    return revision, methods, list(unique.values())


async def record(
    conn: AConn, revision: RevisionRef, methods: frozenset[str], claims: Sequence[Claim]
) -> Recorded:
    """Make ``claims`` the evidence of ``revision.asset_id`` for ``methods``, atomically.

    Returns ``stale`` (nothing written) unless the asset is live and ``revision`` is its current,
    fetched revision. Evidence of these methods that is not in ``claims`` (on this or an older
    revision) is removed, and a relationship left without evidence is deleted. A claim that is
    already stored keeps its row and review, and takes the new score.
    """
    revision, methods, plan = _validated(revision, methods, claims)
    for _ in range(MAX_ATTEMPTS):
        try:
            async with conn.transaction():
                return await _record_once(conn, revision, methods, plan)
        except RETRYABLE:
            continue
        except psycopg.errors.ForeignKeyViolation:
            raise InvalidClaim("a claim names an asset that does not exist") from None
    raise StoreBusy("the write lost its race too often")


async def _record_once(
    conn: AConn, revision: RevisionRef, methods: frozenset[str], plan: list[Claim]
) -> Recorded:
    state = await rows.lock_asset(conn, revision.asset_id)
    if state is None or not state[0] or state[1] != revision.revision_id or state[2] != "fetched":
        return Recorded(status="stale")
    existing = await rows.existing_evidence(conn, revision.asset_id, sorted(methods))
    keys: list[RelKey] = [(c.subject_asset_id, c.predicate, c.object_key) for c in plan]
    ids = await rows.lock_relationships(conn, keys, [e.key[0] for e in existing])
    await rows.set_object_assets(
        conn,
        {
            ids[(c.subject_asset_id, c.predicate, c.object_key)]: c.object_asset_id
            for c in plan
            if c.object_asset_id is not None
        },
    )
    carried = _carried_reviews(existing)
    have = {e.key for e in existing}
    desired: dict[ClaimKey, rows.NewRow] = {}
    for c in plan:
        rel = ids[(c.subject_asset_id, c.predicate, c.object_key)]
        key: ClaimKey = (rel, revision.revision_id, c.method, anchor_text(c.anchor), c.qualifier)
        status, at = carried.get((rel, c.method), ("candidate", None))
        desired[key] = rows.NewRow(
            key,
            status if vocab.is_inferred(c.method) else "explicit",
            c.score,
            at if vocab.is_inferred(c.method) else None,
        )
    fresh = [row for key, row in desired.items() if key not in have]
    added = await rows.insert_evidence(conn, revision.asset_id, fresh)
    scored = {e.id: desired[e.key].score for e in existing if e.key in desired}
    await rows.set_scores(conn, {i: score for i, score in scored.items() if score is not None})
    stale = [e.id for e in existing if e.key not in desired]
    touched = await rows.delete_evidence(conn, stale)
    await rows.delete_empty(conn, sorted(set(touched), key=str))
    return Recorded(
        status="written", added=added, removed=len(stale), kept=len(desired) - len(fresh)
    )


def _stamp(row: rows.Existing) -> tuple[datetime, str]:
    return (row.reviewed_at or datetime.min.replace(tzinfo=UTC), str(row.id))


def _carried_reviews(
    existing: Sequence[rows.Existing],
) -> dict[tuple[UUID, str], tuple[str, datetime]]:
    """The latest review per (relationship, method) of the asset's own earlier evidence."""
    latest: dict[tuple[UUID, str], rows.Existing] = {}
    for row in existing:
        if row.reviewed_at is None:
            continue
        slot = (row.key[0], row.key[2])
        best = latest.get(slot)
        if best is None or _stamp(row) > _stamp(best):
            latest[slot] = row
    return {
        slot: (row.review_status, row.reviewed_at)
        for slot, row in latest.items()
        if row.review_status in ("confirmed", "rejected") and row.reviewed_at is not None
    }


async def set_review(conn: AConn, evidence_id: UUID, status: str) -> bool:
    """Set the review status of inferred evidence. ``False`` for an unknown id."""
    if not is_exactly(evidence_id, UUID):
        raise InvalidClaim("the evidence id must be a UUID")
    if type(status) is not str or status not in vocab.REVIEWABLE_STATUSES:
        raise InvalidClaim("the status must be candidate, confirmed or rejected")
    async with conn.transaction():
        cursor = await conn.execute(
            "SELECT method FROM relationship_evidence WHERE id = %s FOR UPDATE", (evidence_id,)
        )
        found = await cursor.fetchone()
        if found is None:
            return False
        if not vocab.is_inferred(found[0]):
            raise InvalidClaim("explicit evidence has no review status to change")
        await conn.execute(
            "UPDATE relationship_evidence SET review_status = %s, reviewed_at = clock_timestamp() "
            "WHERE id = %s",
            (status, evidence_id),
        )
    return True


async def resolve(conn: AConn, object_key: str, asset_id: UUID | None) -> int:
    """Set (``None``: clear) the resolved object asset of every relationship with this key."""
    if not vocab.is_object_key(object_key):
        raise InvalidClaim("the object key is not a valid key")
    if asset_id is not None and not is_exactly(asset_id, UUID):
        raise InvalidClaim("the asset id must be a UUID or None")
    try:
        async with conn.transaction():
            cursor = await conn.execute(
                "UPDATE relationships SET object_asset_id = %s WHERE object_key = %s",
                (asset_id, object_key),
            )
            return cursor.rowcount
    except psycopg.errors.ForeignKeyViolation:
        raise InvalidClaim("the asset does not exist") from None
