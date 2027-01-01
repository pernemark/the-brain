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

from brain.core import text_policy
from brain.core.catalog import text_checks
from brain.core.catalog.errors import InvalidInput, RevisionConflict
from brain.core.coverage_policy import reason_ok
from brain.core.exact_types import is_exactly
from brain.core.utc_times import to_utc

CRAWL_STATUSES = ("fetched", "failed", "denied", "skipped")
_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class RevisionInput:
    """One observation. ``content_hash``: lower-case hex SHA-256, required exactly when fetched.

    ``link_history`` is the history of the item's collection that ``canonical_url`` was captured
    under (M12-106); without a link it is not stored.

    ``reason`` is required for a revision that is not fetched and refused for one that is: a fixed
    code (``denied``, ``max_item_bytes``, an error class), never exception text, content, a path or
    a principal. A later observation of the same non-fetched source revision updates status and
    reason together; a fetched revision is never downgraded.
    """

    source_revision: str
    crawl_status: str = "fetched"
    content_hash: str | None = None
    media_type: str | None = None
    owner: str | None = None
    canonical_url: str | None = None
    fetched_at: datetime | None = None
    reason: str | None = None
    link_history: str | None = None

    def __post_init__(self) -> None:
        # Exactly `str`, checked before any strip, comparison or hash: a subclass could answer
        # `==` for any value and skip `RevisionConflict`, and a non-`str` must not reach `.strip()`.
        if not is_exactly(self.source_revision, str):
            raise InvalidInput("source revision must be a string")
        text_checks.check(
            (self.source_revision, text_policy.MAX_KEY_BYTES, False),
            (self.owner, text_policy.MAX_OWNER_BYTES, True),
            (self.canonical_url, text_policy.MAX_URL_BYTES, True),
            (self.link_history, text_policy.MAX_KEY_BYTES, True),
        )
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
        if self.crawl_status == "fetched":
            if self.reason is not None:
                raise InvalidInput("a fetched revision has no reason")
        elif self.reason is None or not reason_ok(self.reason):
            raise InvalidInput("a revision that is not fetched needs a reason code")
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
    (a retry, which may succeed): status and reason change together, and a fetched observation sets
    the reason to null. A fetched revision is never changed, never downgraded by a failed, denied
    or skipped observation (it stays fetched, reason null); seeing it again with another hash
    raises :class:`RevisionConflict`. Only the link of a fetched revision follows: the same content
    fetched again under another link, or under another history, stores both
    (``docs/work/M12-106.md`` decisions 5 and 10), and nothing else of the row changes. A
    ``removed`` revision (``revision_removal``) is not changed by an observation without content;
    one with content fetches it anew, and is a conflict while the removal of other bytes is not
    finished.
    ``evidence_id`` is the asset's current evidence at the
    moment the revision is first recorded.
    """
    cursor = await conn.execute(
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, media_type, owner, "
        "canonical_url, crawl_status, evidence_id, fetched_at, reason, link_history) "
        "SELECT a.id, %s, %s, %s, %s, %s, %s, a.current_evidence_id, coalesce(%s, now()), %s, %s "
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
            revision.reason,
            None if revision.canonical_url is None else revision.link_history,
            asset_id,
        ),
    )
    inserted = await cursor.fetchone()
    if inserted is not None:
        return UUID(str(inserted[0]))
    cursor = await conn.execute(
        "SELECT id, crawl_status, content_hash FROM asset_revisions "
        "WHERE asset_id = %s AND source_revision = %s FOR NO KEY UPDATE",
        (asset_id, revision.source_revision),
    )
    existing = await cursor.fetchone()
    if existing is None:  # the asset does not exist: the INSERT ... SELECT matched no row
        raise InvalidInput("unknown asset")
    revision_id, status, stored_hash = UUID(str(existing[0])), existing[1], existing[2]
    if status == "removed":
        # An operator removed this copy (M12-111). Only the source showing the same revision with
        # content takes the row back; while the old hash stands, only with those bytes.
        if revision.crawl_status != "fetched":
            return revision_id
        if stored_hash is not None and revision.content_hash != stored_hash:
            raise RevisionConflict("a revision that is being removed has another content hash")
    if status == "fetched":
        if revision.crawl_status == "fetched" and revision.content_hash != stored_hash:
            raise RevisionConflict("a fetched revision was seen again with another content hash")
        if revision.crawl_status == "fetched" and revision.canonical_url is not None:
            await conn.execute(
                "UPDATE asset_revisions SET canonical_url = %s, link_history = %s WHERE id = %s "
                "AND (canonical_url, link_history) IS DISTINCT FROM (%s, %s::text)",
                (
                    revision.canonical_url,
                    revision.link_history,
                    revision_id,
                    revision.canonical_url,
                    revision.link_history,
                ),
            )
        return revision_id
    await conn.execute(
        "UPDATE asset_revisions SET crawl_status = %s, content_hash = %s, "
        "media_type = coalesce(%s, media_type), owner = coalesce(%s, owner), "
        "link_history = CASE WHEN %s::text IS NULL THEN link_history ELSE %s END, "
        "canonical_url = coalesce(%s, canonical_url), fetched_at = coalesce(%s, now()), "
        "reason = %s WHERE id = %s",
        (
            revision.crawl_status,
            revision.content_hash,
            revision.media_type,
            revision.owner,
            revision.canonical_url,
            revision.link_history,
            revision.canonical_url,
            revision.fetched_at,
            revision.reason,
            revision_id,
        ),
    )
    return revision_id


async def is_fetched(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str, source_revision: str
) -> bool:
    """Whether the asset ``(source_id, external_id)`` already holds ``source_revision`` as a
    fetched revision. A read, with no lock: the caller holds the source's checkpoint lock."""
    cursor = await conn.execute(
        "SELECT 1 FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s AND r.source_revision = %s "
        "AND r.crawl_status = 'fetched'",
        (source_id, external_id, source_revision),
    )
    return await cursor.fetchone() is not None
