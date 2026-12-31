"""The SQL of the link job: tracker keys, pending revisions and the parse record (M09-8).

The pending query is the one place the job reads the catalog's location and page URL; they are
parser input and the base of the ``rel:`` rewrite. Every function runs in one short transaction of
its own and takes no access decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import psycopg

AConn = psycopg.AsyncConnection[Any]

# The source types whose items are Jira issues, as an SQL list (M06-20): self-hosted and Cloud.
JIRA_TYPES: Final = "('jira', 'jiracloud')"

# The collections of enabled Jira sources whose id is a project key of the parser's grammar, and
# the digest of that set, from one statement.
_KEYS = (
    'WITH k AS (SELECT DISTINCT c.external_id COLLATE "C" AS key FROM collections c '
    "JOIN sources s ON s.id = c.source_id AND s.enabled "
    f"AND s.connector_type IN {JIRA_TYPES} "
    "WHERE c.external_id COLLATE \"C\" ~ '^[A-Z][A-Z0-9_]{1,9}$') "
    "SELECT coalesce(array_agg(key ORDER BY key), '{}'), "
    "encode(sha256(convert_to(coalesce(string_agg(key, E'\\n' ORDER BY key), ''), 'UTF8')), "
    "'hex') FROM k"
)

_PENDING = (
    "SELECT r.id, a.id, r.content_hash, r.media_type, x.extraction_id, a.path, "
    "CASE WHEN s.connector_type = 'web' THEN a.canonical_url END, d.location "
    "FROM assets a JOIN sources s ON s.id = a.source_id "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "LEFT JOIN revision_extractions x ON x.revision_id = r.id "
    "LEFT JOIN relationship_links l ON l.revision_id = r.id "
    "CROSS JOIN LATERAL (SELECT encode(sha256(convert_to(a.path, 'UTF8')), 'hex') AS location) d "
    "WHERE a.source_id = %(source)s AND a.deleted_at IS NULL "
    "AND (%(after)s::uuid IS NULL OR r.id > %(after)s) "
    "AND (l.revision_id IS NULL OR l.method_version <> %(version)s "
    "OR l.extraction_id IS DISTINCT FROM x.extraction_id "
    "OR l.location_digest <> d.location OR l.keys_digest <> %(keys)s) "
    "ORDER BY r.id LIMIT %(limit)s"
)

_PUT = (
    "INSERT INTO relationship_links (revision_id, asset_id, extraction_id, location_digest, "
    "keys_digest, method_version, file_parser, refused, truncated) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (revision_id) DO UPDATE SET extraction_id = EXCLUDED.extraction_id, "
    "location_digest = EXCLUDED.location_digest, keys_digest = EXCLUDED.keys_digest, "
    "method_version = EXCLUDED.method_version, file_parser = EXCLUDED.file_parser, "
    "refused = EXCLUDED.refused, truncated = EXCLUDED.truncated, parsed_at = now()"
)


# One ``store.record`` replaces the evidence of every earlier revision of the asset, so their rows
# say nothing any more. The catalog reuses a revision row when content goes back (A, B, A).
_FORGET = "DELETE FROM relationship_links WHERE asset_id = %s AND revision_id <> %s"


@dataclass(frozen=True, slots=True, repr=False)
class Pending:
    """A current revision to parse. ``location`` and ``base`` are parser input only."""

    revision_id: UUID
    asset_id: UUID
    content_hash: str
    media_type: str | None
    extraction_id: UUID | None
    location: str
    base: str | None
    location_digest: str

    def __repr__(self) -> str:
        return f"Pending(revision_id={self.revision_id})"


async def tracker_keys(conn: AConn) -> tuple[frozenset[str], str]:
    async with conn.transaction():
        row = await (await conn.execute(_KEYS)).fetchone()
    assert row is not None  # an aggregate
    return frozenset(row[0]), row[1]


async def pending_page(
    conn: AConn,
    source_id: UUID,
    after: UUID | None,
    *,
    keys_digest: str,
    method_version: int,
    limit: int,
) -> list[Pending]:
    params = {
        "source": source_id,
        "after": after,
        "keys": keys_digest,
        "version": method_version,
        "limit": limit,
    }
    async with conn.transaction():
        cursor = await conn.execute(_PENDING, params)
        return [Pending(*row) for row in await cursor.fetchall()]


async def put_link(
    conn: AConn,
    pending: Pending,
    *,
    extraction_id: UUID | None,
    keys_digest: str,
    method_version: int,
    file_parser: str | None,
    refused: str | None,
    truncated: bool,
) -> None:
    params = (
        pending.revision_id,
        pending.asset_id,
        extraction_id,
        pending.location_digest,
        keys_digest,
        method_version,
        file_parser,
        refused,
        truncated,
    )
    async with conn.transaction():
        await conn.execute(_FORGET, (pending.asset_id, pending.revision_id))
        await conn.execute(_PUT, params)


async def source_enabled(conn: AConn, source_id: UUID) -> bool:
    async with conn.transaction():
        query = "SELECT 1 FROM sources WHERE id = %s AND enabled"
        return await (await conn.execute(query, (source_id,))).fetchone() is not None
