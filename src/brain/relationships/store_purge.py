"""What the purge takes out of the relationship store (``docs/work/M12-6.md`` decisions 4 and 5).

Both functions run in the caller's transaction, which already holds the purged items (the lock
order of the store: items, then relationships by id). A relationship goes when its subject is
purged, and when a purge took its last evidence, because its ``object_key`` came from that text.
One that points to a purged item stays, unresolved.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from brain.relationships.store_rows import AConn

__all__ = ["forget", "forget_revisions", "hold"]


async def hold(conn: AConn, asset_ids: Sequence[UUID]) -> None:
    """Lock every relationship these assets are the subject, the object or an evidence of."""
    await conn.execute(
        "SELECT r.id FROM relationships r WHERE r.subject_asset_id = ANY(%(ids)s) "
        "OR r.object_asset_id = ANY(%(ids)s) OR r.id IN (SELECT e.relationship_id "
        "FROM relationship_evidence e WHERE e.evidence_asset_id = ANY(%(ids)s)) "
        "ORDER BY r.id FOR UPDATE",
        {"ids": list(asset_ids)},
    )


async def forget(conn: AConn, asset_ids: Sequence[UUID]) -> int:
    """Remove what these purged assets are the subject or the evidence of; the number of
    relationships removed. The object stays set on a row that points to one: every read takes a
    deleted object for none, and it is resolved again if the asset returns."""
    ids = (list(asset_ids),)
    subjects = await conn.execute("DELETE FROM relationships WHERE subject_asset_id = ANY(%s)", ids)
    cursor = await conn.execute(
        "DELETE FROM relationship_evidence WHERE evidence_asset_id = ANY(%s) "
        "RETURNING relationship_id",
        ids,
    )
    left = [row[0] for row in await cursor.fetchall()]
    empty = await conn.execute(
        "DELETE FROM relationships r WHERE r.id = ANY(%s) AND NOT EXISTS "
        "(SELECT 1 FROM relationship_evidence e WHERE e.relationship_id = r.id)",
        (left,),
    )
    return subjects.rowcount + empty.rowcount


_MADE_OF = (
    "DELETE FROM relationship_links WHERE revision_id = ANY(%s)",
    "DELETE FROM relationship_inferences WHERE revision_id = ANY(%s)",
    "DELETE FROM relationship_vectors WHERE revision_id = ANY(%s)",
)


async def forget_revisions(conn: AConn, revision_ids: Sequence[UUID]) -> int:
    """Under :func:`hold` of their item (M12-111): remove the evidence of these revisions, each
    relationship that has none left, and what was parsed, inferred and computed from them; the
    number of relationships removed."""
    ids = (list(revision_ids),)
    for statement in _MADE_OF:
        await conn.execute(statement, ids)
    cursor = await conn.execute(
        "DELETE FROM relationship_evidence WHERE evidence_revision_id = ANY(%s) "
        "RETURNING relationship_id",
        ids,
    )
    left = [row[0] for row in await cursor.fetchall()]
    empty = await conn.execute(
        "DELETE FROM relationships r WHERE r.id = ANY(%s) AND NOT EXISTS "
        "(SELECT 1 FROM relationship_evidence e WHERE e.relationship_id = r.id)",
        (left,),
    )
    return empty.rowcount
