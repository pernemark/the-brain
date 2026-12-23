"""The SQL of relationship inference (M09-9). Ids, keys, anchors and vectors only; no content.

Every function runs in one short transaction of its own on the given connection (a savepoint
inside the caller's) and takes no access decision. A *target* of an asset is the resolved object
asset (``asset:<id>``) or else the object key of a relationship it is the subject of, with explicit
evidence on its current revision.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.relationships import vocabulary_policy as vocab

AConn = psycopg.AsyncConnection[Any]
_EXPLICIT = sorted(vocab.EXPLICIT_METHODS)

_TARGET = (
    "(CASE WHEN r.object_asset_id IS NOT NULL THEN 'asset:' || r.object_asset_id::text "
    'ELSE r.object_key END) COLLATE "C"'
)
# The same expression over the alias ``rel``, for statements where ``r`` is a revision.
_REL_TARGET = _TARGET.replace("r.", "rel.")
# The digest of a target set, the one definition: distinct targets in bytewise order.
_DIGEST = (
    "encode(sha256(convert_to(coalesce(string_agg(DISTINCT t, E'\\n' ORDER BY t), ''), 'UTF8')), "
    "'hex')"
)
# The target rows of the revision ``{revision}``: explicit evidence of its own asset on it.
_ROWS = (
    f"SELECT {_REL_TARGET} AS t FROM asset_revisions own "
    "JOIN relationship_evidence e ON e.evidence_asset_id = own.asset_id "
    "AND e.evidence_revision_id = own.id AND e.method = ANY(%(explicit)s) "
    "JOIN relationships rel ON rel.id = e.relationship_id "
    "AND rel.subject_asset_id = own.asset_id "
    "WHERE own.id = {revision}"
)
_TARGETS = (
    f"WITH mine AS ({_ROWS.format(revision='%(revision)s')}) "
    f"SELECT array_agg(DISTINCT t ORDER BY t), {_DIGEST} FROM mine"
)

# A live asset on its current fetched revision (aliases ``a`` and ``r``).
_CURRENT = (
    "FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
)

_PENDING = (
    f"SELECT a.id, r.id {_CURRENT}"
    "LEFT JOIN relationship_inferences i ON i.revision_id = r.id "
    "LEFT JOIN revision_extractions x ON x.revision_id = r.id "
    f"CROSS JOIN LATERAL (SELECT {_DIGEST} AS digest "
    f"FROM ({_ROWS.format(revision='r.id')}) AS mine) AS d "
    "WHERE a.source_id = %(source)s AND a.deleted_at IS NULL "
    "AND (%(after)s::uuid IS NULL OR r.id > %(after)s) "
    # Only after the link job: until then the revision's explicit evidence is not recorded.
    "AND EXISTS (SELECT 1 FROM relationship_links l WHERE l.revision_id = r.id) "
    "AND (i.revision_id IS NULL OR i.space_key IS DISTINCT FROM %(space)s "
    "OR i.method_version IS DISTINCT FROM %(version)s "
    "OR i.extraction_id IS DISTINCT FROM x.extraction_id "
    "OR i.targets_digest IS DISTINCT FROM d.digest) "
    "ORDER BY r.id LIMIT %(limit)s"
)

# The (asset, target) pairs of every live asset, for the given targets.
_SUBJECTS = (
    "WITH hits AS (SELECT DISTINCT a.id AS x, " + _REL_TARGET + " AS t "
    "FROM relationships rel "
    "JOIN assets a ON a.id = rel.subject_asset_id AND a.deleted_at IS NULL "
    "JOIN asset_revisions v ON v.id = a.current_revision_id AND v.asset_id = a.id "
    "AND v.crawl_status = 'fetched' "
    "WHERE (rel.object_asset_id = ANY(%(ids)s) "
    "OR (rel.object_asset_id IS NULL AND rel.object_key = ANY(%(targets)s))) "
    "AND EXISTS (SELECT 1 FROM relationship_evidence e WHERE e.relationship_id = rel.id "
    "AND e.evidence_asset_id = a.id AND e.evidence_revision_id = v.id "
    "AND e.method = ANY(%(explicit)s))) "
    "SELECT t, array_agg(x) FROM hits GROUP BY t HAVING count(*) <= %(fanin)s"
)
_TARGETS_OF = (
    "SELECT a.id, array_agg(DISTINCT " + _REL_TARGET + ") "
    "FROM assets a JOIN asset_revisions v ON v.id = a.current_revision_id AND v.asset_id = a.id "
    "AND v.crawl_status = 'fetched' "
    "JOIN relationship_evidence e ON e.evidence_asset_id = a.id AND e.evidence_revision_id = v.id "
    "AND e.method = ANY(%(explicit)s) "
    "JOIN relationships rel ON rel.id = e.relationship_id AND rel.subject_asset_id = a.id "
    "WHERE a.id = ANY(%(assets)s) AND a.deleted_at IS NULL GROUP BY a.id"
)
_FIRST_ANCHOR = (
    "SELECT e.anchor FROM relationship_evidence e "
    "JOIN relationships r ON r.id = e.relationship_id AND r.subject_asset_id = e.evidence_asset_id "
    "WHERE e.evidence_asset_id = %(asset)s AND e.evidence_revision_id = %(revision)s "
    f"AND e.method = ANY(%(explicit)s) AND {_TARGET} = ANY(%(shared)s) "
    "ORDER BY e.id LIMIT 1"
)

_VECTOR = (
    "SELECT extraction_id, vector FROM relationship_vectors "
    "WHERE revision_id = %s AND space_key = %s"
)
_PUT_VECTOR = (
    "INSERT INTO relationship_vectors "
    "(revision_id, asset_id, space_key, dimension, vector, extraction_id) "
    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (revision_id, space_key) DO UPDATE SET "
    "dimension = EXCLUDED.dimension, vector = EXCLUDED.vector, "
    "extraction_id = EXCLUDED.extraction_id, created_at = now()"
)
_VECTOR_PAGE = (
    "SELECT v.revision_id, a.id, v.vector FROM relationship_vectors v "
    "JOIN assets a ON a.id = v.asset_id AND a.current_revision_id = v.revision_id "
    "AND a.deleted_at IS NULL "
    "JOIN asset_revisions r ON r.id = v.revision_id AND r.crawl_status = 'fetched' "
    "WHERE v.space_key = %(space)s "
    "AND (%(after)s::uuid IS NULL OR v.revision_id > %(after)s) "
    "ORDER BY v.revision_id LIMIT %(limit)s"
)
_LINKED = "SELECT 1 FROM relationship_links WHERE revision_id = %s"
# One ``store.record`` replaces the inferred evidence of every earlier revision of the asset, so
# their rows say nothing any more. The catalog reuses a revision row when content goes back.
_FORGET = "DELETE FROM relationship_inferences WHERE asset_id = %s AND revision_id <> %s"
_PUT_INFERENCE = (
    "INSERT INTO relationship_inferences (revision_id, asset_id, space_key, extraction_id, "
    "targets_digest, method_version) VALUES (%s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (revision_id) DO UPDATE SET space_key = EXCLUDED.space_key, "
    "extraction_id = EXCLUDED.extraction_id, targets_digest = EXCLUDED.targets_digest, "
    "method_version = EXCLUDED.method_version, inferred_at = now()"
)


@dataclass(frozen=True, slots=True)
class Subject:
    asset_id: UUID
    revision_id: UUID


async def _fetch(conn: AConn, query: str, params: Any) -> list[tuple[Any, ...]]:
    async with conn.transaction():
        cursor = await conn.execute(query.encode(), params)
        return await cursor.fetchall()


async def source_enabled(conn: AConn, source_id: UUID) -> bool:
    query = "SELECT 1 FROM sources WHERE id = %s AND enabled"
    return bool(await _fetch(conn, query, (source_id,)))


async def linked(conn: AConn, revision_id: UUID) -> bool:
    """Whether the link job has recorded the revision."""
    return bool(await _fetch(conn, _LINKED, (revision_id,)))


async def pending_page(
    conn: AConn,
    source_id: UUID,
    after: UUID | None,
    *,
    space_key: str | None,
    method_version: int,
    limit: int,
) -> list[Subject]:
    """The source's current revisions that need inference, after revision ``after``."""
    params = {
        "source": source_id,
        "after": after,
        "space": space_key,
        "version": method_version,
        "explicit": _EXPLICIT,
        "limit": limit,
    }
    return [Subject(row[0], row[1]) for row in await _fetch(conn, _PENDING, params)]


async def targets_with_digest(conn: AConn, revision_id: UUID) -> tuple[list[str], str]:
    """The targets of the revision's asset and their digest, from **one** statement, so the
    digest always describes exactly the returned set."""
    params = {"revision": revision_id, "explicit": _EXPLICIT}
    ((targets, digest),) = await _fetch(conn, _TARGETS, params)
    return ([] if targets is None else list(targets)), digest


async def subjects_of(
    conn: AConn, targets: Sequence[str], asset_ids: Sequence[UUID], fanin: int
) -> dict[str, list[UUID]]:
    """For each of ``targets`` with at most ``fanin`` live subjects, those subjects. A target
    over the cap is absent. ``asset_ids`` are the ids the ``asset:`` targets name."""
    params = {
        "targets": list(targets),
        "ids": list(asset_ids),
        "explicit": _EXPLICIT,
        "fanin": fanin,
    }
    wanted = set(targets)
    rows = await _fetch(conn, _SUBJECTS, params)
    return {row[0]: list(row[1]) for row in rows if row[0] in wanted}


async def targets_of(conn: AConn, asset_ids: Sequence[UUID]) -> dict[UUID, set[str]]:
    params = {"assets": list(asset_ids), "explicit": _EXPLICIT}
    return {row[0]: set(row[1]) for row in await _fetch(conn, _TARGETS_OF, params)}


async def first_anchor(conn: AConn, subject: Subject, shared: Sequence[str]) -> str | None:
    """The anchor of the subject's first explicit evidence row (by id) on a shared target."""
    params = {
        "asset": subject.asset_id,
        "revision": subject.revision_id,
        "explicit": _EXPLICIT,
        "shared": list(shared),
    }
    rows = await _fetch(conn, _FIRST_ANCHOR, params)
    return rows[0][0] if rows else None


async def vector_of(conn: AConn, revision_id: UUID, space_key: str) -> tuple[UUID, bytes] | None:
    rows = await _fetch(conn, _VECTOR, (revision_id, space_key))
    return (rows[0][0], bytes(rows[0][1])) if rows else None


async def put_vector(
    conn: AConn,
    subject: Subject,
    space_key: str,
    dimension: int,
    vector: bytes,
    extraction_id: UUID,
) -> None:
    params = (
        subject.revision_id,
        subject.asset_id,
        space_key,
        dimension,
        vector,
        extraction_id,
    )
    async with conn.transaction():
        await conn.execute(_PUT_VECTOR, params)


async def delete_vectors(conn: AConn, revision_id: UUID) -> None:
    """Drop the revision's vectors of every space: its current extraction gives no text."""
    async with conn.transaction():
        await conn.execute(
            "DELETE FROM relationship_vectors WHERE revision_id = %s", (revision_id,)
        )


async def vector_page(
    conn: AConn, space_key: str, after: UUID | None, limit: int
) -> list[tuple[UUID, UUID, bytes]]:
    """(revision id, asset id, vector) of one space on current revisions of live assets."""
    params = {"space": space_key, "after": after, "limit": limit}
    return [(r[0], r[1], bytes(r[2])) for r in await _fetch(conn, _VECTOR_PAGE, params)]


async def put_inference(
    conn: AConn,
    subject: Subject,
    *,
    space_key: str | None,
    extraction_id: UUID | None,
    targets_digest: str,
    method_version: int,
) -> None:
    params = (
        subject.revision_id,
        subject.asset_id,
        space_key,
        extraction_id,
        targets_digest,
        method_version,
    )
    async with conn.transaction():
        await conn.execute(_FORGET, (subject.asset_id, subject.revision_id))
        await conn.execute(_PUT_INFERENCE, params)
