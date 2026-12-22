"""SQL steps of ``store.record`` (each takes the open connection and runs in its transaction)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.relationships.errors import StoreBusy

AConn = psycopg.AsyncConnection[Any]
MAX_ATTEMPTS = 3
RelKey = tuple[UUID, str, str]
ClaimKey = tuple[
    UUID, UUID, str, str, str | None
]  # relationship, revision, method, anchor, qualifier


@dataclass(frozen=True, slots=True)
class Existing:
    """One stored evidence row of the asset being recorded."""

    id: UUID
    key: ClaimKey
    review_status: str
    reviewed_at: datetime | None


@dataclass(frozen=True, slots=True)
class NewRow:
    """One evidence row to insert."""

    key: ClaimKey
    review_status: str
    score: float | None
    reviewed_at: datetime | None


async def lock_asset(conn: AConn, asset_id: UUID) -> tuple[Any, ...] | None:
    """Lock the evidence asset; its liveness, current revision and that revision's status."""
    cursor = await conn.execute(
        "SELECT a.deleted_at IS NULL, a.current_revision_id, r.crawl_status FROM assets a "
        "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
        "WHERE a.id = %s FOR UPDATE OF a",
        (asset_id,),
    )
    return await cursor.fetchone()


async def existing_evidence(conn: AConn, asset_id: UUID, methods: Sequence[str]) -> list[Existing]:
    cursor = await conn.execute(
        "SELECT id, relationship_id, evidence_revision_id, method, anchor, qualifier, "
        "review_status, reviewed_at FROM relationship_evidence "
        "WHERE evidence_asset_id = %s AND method = ANY(%s)",
        (asset_id, list(methods)),
    )
    return [
        Existing(row[0], (row[1], row[2], row[3], row[4], row[5]), row[6], row[7])
        for row in await cursor.fetchall()
    ]


async def lock_relationships(
    conn: AConn, keys: Sequence[RelKey], extra_ids: Sequence[UUID]
) -> dict[RelKey, UUID]:
    """Lock (ascending id) and, where missing, create the relationships of ``keys``.

    Also locks ``extra_ids``. Returns the id of each key. New rows are inserted in key order; a
    key another writer created meanwhile is found and locked by the next pass.
    """
    ordered = sorted(set(keys), key=lambda k: (str(k[0]), k[1], k[2]))
    for _ in range(MAX_ATTEMPTS):
        found = await _lock_existing(conn, ordered, extra_ids)
        missing = [key for key in ordered if key not in found]
        if not missing:
            return found
        await _insert_missing(conn, missing)
    raise StoreBusy("a relationship could not be locked")


async def _lock_existing(
    conn: AConn, keys: Sequence[RelKey], extra_ids: Sequence[UUID]
) -> dict[RelKey, UUID]:
    cursor = await conn.execute(
        "SELECT r.id, r.subject_asset_id, r.predicate, r.object_key FROM relationships r "
        "WHERE r.id = ANY(%s) OR (r.subject_asset_id, r.predicate, r.object_key) IN "
        "(SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[])) ORDER BY r.id FOR UPDATE",
        (list(extra_ids), [k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys]),
    )
    wanted = set(keys)
    return {
        (row[1], row[2], row[3]): row[0]
        for row in await cursor.fetchall()
        if (row[1], row[2], row[3]) in wanted
    }


async def _insert_missing(conn: AConn, keys: Sequence[RelKey]) -> None:
    await conn.execute(
        "INSERT INTO relationships (subject_asset_id, predicate, object_key) "
        "SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[]) ON CONFLICT DO NOTHING",
        ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys]),
    )


async def set_object_assets(conn: AConn, objects: dict[UUID, UUID]) -> None:
    """Set ``object_asset_id`` of each relationship id to the given asset (when it differs)."""
    if not objects:
        return
    await conn.execute(
        "UPDATE relationships r SET object_asset_id = v.o "
        "FROM unnest(%s::uuid[], %s::uuid[]) AS v (id, o) "
        "WHERE r.id = v.id AND r.object_asset_id IS DISTINCT FROM v.o",
        (list(objects), list(objects.values())),
    )


async def insert_evidence(conn: AConn, asset_id: UUID, rows: Sequence[NewRow]) -> int:
    """Insert ``rows`` (existing claims are skipped); the count inserted."""
    if not rows:
        return 0
    cursor = await conn.execute(
        "INSERT INTO relationship_evidence (relationship_id, evidence_asset_id, "
        "evidence_revision_id, method, anchor, qualifier, review_status, score, reviewed_at) "
        "SELECT v.rel, %s, v.rev, v.method, v.anchor, v.qualifier, v.status, v.score, v.at "
        "FROM unnest(%s::uuid[], %s::uuid[], %s::text[], %s::text[], %s::text[], %s::text[], "
        "%s::float8[], %s::timestamptz[]) AS v (rel, rev, method, anchor, qualifier, status, "
        "score, at) ON CONFLICT DO NOTHING RETURNING id",
        (
            asset_id,
            [r.key[0] for r in rows],
            [r.key[1] for r in rows],
            [r.key[2] for r in rows],
            [r.key[3] for r in rows],
            [r.key[4] for r in rows],
            [r.review_status for r in rows],
            [r.score for r in rows],
            [r.reviewed_at for r in rows],
        ),
    )
    return len(await cursor.fetchall())


async def set_scores(conn: AConn, scores: dict[UUID, float]) -> None:
    """Set the score of each kept evidence row id to the newly computed one (when it differs)."""
    if not scores:
        return
    await conn.execute(
        "UPDATE relationship_evidence e SET score = v.score "
        "FROM unnest(%s::uuid[], %s::float8[]) AS v (id, score) "
        "WHERE e.id = v.id AND e.score IS DISTINCT FROM v.score",
        (list(scores), list(scores.values())),
    )


async def delete_evidence(conn: AConn, ids: Sequence[UUID]) -> list[UUID]:
    """Delete evidence rows; the relationship ids that lost one."""
    if not ids:
        return []
    cursor = await conn.execute(
        "DELETE FROM relationship_evidence WHERE id = ANY(%s) RETURNING relationship_id",
        (list(ids),),
    )
    return [row[0] for row in await cursor.fetchall()]


async def delete_empty(conn: AConn, relationship_ids: Sequence[UUID]) -> None:
    """Delete the relationships among ``relationship_ids`` that hold no evidence now.

    The rows are locked by the caller; the check is repeated here, in the statement, so an
    evidence row committed meanwhile keeps its relationship (and is never cascaded away).
    """
    if not relationship_ids:
        return
    await conn.execute(
        "DELETE FROM relationships r WHERE r.id = ANY(%s) AND NOT EXISTS "
        "(SELECT 1 FROM relationship_evidence e WHERE e.relationship_id = r.id)",
        (list(relationship_ids),),
    )
