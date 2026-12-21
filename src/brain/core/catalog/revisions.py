"""Asset revisions: what was observed of an asset at one source revision (spec D1, section 5).

``record`` is idempotent on ``(asset_id, source_revision)``. The caller holds the asset row locked
(``assets.apply_change`` does), so concurrent writers for one asset are serialised.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import InvalidInput, RevisionConflict
from brain.core.exact_types import is_exactly
from brain.core.utc_times import to_utc

CRAWL_STATUSES = ("fetched", "failed", "denied", "skipped")
_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class RevisionInput:
    """One observation. ``content_hash``: lower-case hex SHA-256, required exactly when fetched."""

    source_revision: str
    crawl_status: str = "fetched"
    content_hash: str | None = None
    media_type: str | None = None
    owner: str | None = None
    canonical_url: str | None = None
    fetched_at: datetime | None = None

    def __post_init__(self) -> None:
        # Exactly `str`, checked before any strip, comparison or hash: a subclass could answer
        # `==` for any value and skip `RevisionConflict`, and a non-`str` must not reach `.strip()`.
        if not is_exactly(self.source_revision, str):
            raise InvalidInput("source revision must be a string")
        if self.content_hash is not None and not is_exactly(self.content_hash, str):
            raise InvalidInput("content hash must be a string")
        if not self.source_revision.strip():
            raise InvalidInput("source revision must not be blank")
        if type(self.crawl_status) is not str or self.crawl_status not in CRAWL_STATUSES:
            raise InvalidInput("unknown crawl status")
        if self.crawl_status == "fetched":
            if self.content_hash is None or _HASH.fullmatch(self.content_hash) is None:
                raise InvalidInput("a fetched revision needs a lower-case hex SHA-256 hash")
        elif self.content_hash is not None:
            raise InvalidInput("only a fetched revision has a content hash")
        if self.fetched_at is not None:
            # Stored as a new stdlib UTC datetime (`to_utc`): the given tzinfo is never called
            # or kept, so its code cannot raise or shift the time once it is checked.
            fetched_at = to_utc(self.fetched_at)
            if fetched_at is None:
                raise InvalidInput("fetched_at must be timezone-aware")
            object.__setattr__(self, "fetched_at", fetched_at)


async def record(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, revision: RevisionInput
) -> UUID:
    """Insert the revision, or return the existing row for the same ``source_revision``.

    A revision that was not fetched is updated by a later observation of the same source revision
    (a retry that succeeds). A fetched revision is never changed: seeing it again with another
    hash raises :class:`RevisionConflict`. ``evidence_id`` is the asset's current evidence at the
    moment the revision is first recorded.
    """
    cursor = await conn.execute(
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, media_type, owner, "
        "canonical_url, crawl_status, evidence_id, fetched_at) "
        "SELECT a.id, %s, %s, %s, %s, %s, %s, a.current_evidence_id, coalesce(%s, now()) "
        "FROM assets a WHERE a.id = %s "
        "ON CONFLICT (asset_id, source_revision) DO NOTHING RETURNING id",
        (
            revision.source_revision,
            revision.content_hash,
            revision.media_type,
            revision.owner,
            revision.canonical_url,
            revision.crawl_status,
            revision.fetched_at,
            asset_id,
        ),
    )
    inserted = await cursor.fetchone()
    if inserted is not None:
        return UUID(str(inserted[0]))
    cursor = await conn.execute(
        "SELECT id, crawl_status, content_hash FROM asset_revisions "
        "WHERE asset_id = %s AND source_revision = %s FOR UPDATE",
        (asset_id, revision.source_revision),
    )
    existing = await cursor.fetchone()
    if existing is None:  # the asset does not exist: the INSERT ... SELECT matched no row
        raise InvalidInput("unknown asset")
    revision_id, status, stored_hash = UUID(str(existing[0])), existing[1], existing[2]
    if status == "fetched":
        if revision.crawl_status == "fetched" and revision.content_hash != stored_hash:
            raise RevisionConflict("a fetched revision was seen again with another content hash")
        return revision_id
    await conn.execute(
        "UPDATE asset_revisions SET crawl_status = %s, content_hash = %s, "
        "media_type = coalesce(%s, media_type), owner = coalesce(%s, owner), "
        "canonical_url = coalesce(%s, canonical_url), fetched_at = coalesce(%s, now()) "
        "WHERE id = %s",
        (
            revision.crawl_status,
            revision.content_hash,
            revision.media_type,
            revision.owner,
            revision.canonical_url,
            revision.fetched_at,
            revision_id,
        ),
    )
    return revision_id
