"""Made-up assets for the tests of ``set_visibility`` (M08-16): each asset is a small description,
and all are written to PostgreSQL at once, also in states the write path refuses. Synthetic data
only."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from brain.permissions.permission_policy import Freshness
from tests.permissions.support import NOW, AConn, scope, user

TEAM = "fake:team/readers"
OTHERS = "fake:team/others"
ALICE = user("alice", TEAM, "fake:team/second")
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
# Two connector types with different windows.
WINDOWS = Freshness(3600, {"brief": 60})
MICROSECOND = timedelta(microseconds=1)
_HASH = "ab" * 32

_ASSETS = (
    "INSERT INTO assets (id, source_id, external_id, path, collection_id, deleted_at) "
    "SELECT id, source, id::text, id::text, collection, CASE WHEN deleted THEN now() END "
    "FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::boolean[]) "
    "AS g (id, source, collection, deleted)"
)
_REVISIONS = (
    "WITH r AS (INSERT INTO asset_revisions "
    "(asset_id, source_revision, content_hash, crawl_status, reason) "
    "SELECT id, 'r1', CASE status WHEN 'fetched' THEN %s END, status, "
    "CASE WHEN status <> 'fetched' THEN 'made-up' END "
    "FROM unnest(%s::uuid[], %s::text[]) AS g (id, status) RETURNING id, asset_id) "
    "UPDATE assets SET current_revision_id = r.id FROM r WHERE assets.id = r.asset_id"
)
_EVIDENCE = (
    "WITH e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    "SELECT id, status, string_to_array(principals, '|'), read_at::timestamptz "
    "FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::text[]) "
    "AS g (id, status, principals, read_at) RETURNING id, asset_id) "
    "UPDATE assets SET current_evidence_id = e.id FROM e WHERE assets.id = e.asset_id"
)


@dataclass(frozen=True)
class Item:
    """One asset: ALICE may see it unless told otherwise. ``read_at`` may be a text that only
    PostgreSQL can hold."""

    source: UUID
    principals: tuple[str, ...] = (TEAM,)
    status: str | None = "known"  # None: no evidence
    read_at: datetime | str = NOW - timedelta(seconds=5)
    revision: str | None = "fetched"  # None: no current revision
    collection: UUID | None = None
    deleted: bool = False
    id: UUID = field(default_factory=uuid4)


async def add(conn: AConn, items: Sequence[Item]) -> None:
    """Write ``items``, each with its revision and evidence as the current ones."""
    await conn.execute(
        _ASSETS.encode(),
        (
            [one.id for one in items],
            [one.source for one in items],
            [one.collection for one in items],
            [one.deleted for one in items],
        ),
    )
    held = [(one.id, one.revision) for one in items if one.revision is not None]
    await conn.execute(_REVISIONS.encode(), (_HASH, [a for a, _ in held], [r for _, r in held]))
    known = [(one.id, one.status, one) for one in items if one.status is not None]
    await conn.execute(
        _EVIDENCE.encode(),
        (
            [asset for asset, _, _ in known],
            [status for _, status, _ in known],
            ["|".join(one.principals) for _, _, one in known],
            [
                one.read_at if isinstance(one.read_at, str) else one.read_at.isoformat()
                for _, _, one in known
            ],
        ),
    )


__all__ = [
    "ALICE",
    "HOUR",
    "MICROSECOND",
    "MINUTE",
    "NOW",
    "OTHERS",
    "TEAM",
    "WINDOWS",
    "Item",
    "add",
    "scope",
]
