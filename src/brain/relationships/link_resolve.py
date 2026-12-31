"""Which asset each relationship's key names, for its subject (M09-8 decisions 5 to 7).

A key resolves only when exactly one live, fetched asset is a candidate and it is not the subject;
none or several leave it unresolved. Only relationships of an explicit method are touched
(``defines`` and keys of other prefixes are never resolved). Rows are locked in ascending id order,
the order ``store.record`` uses. Functions return ids and counts only; no access decision.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from brain.relationships.errors import StoreBusy
from brain.relationships.link_store import JIRA_TYPES
from brain.relationships.store import RETRYABLE
from brain.relationships.store_rows import MAX_ATTEMPTS

AConn = psycopg.AsyncConnection[Any]
RESOLVE_PAGE = 1000

# The relationships a run of source S resolves (decision 7): (a) subject in S, (b) stored object
# in S, (c) a global key that an asset of S, live or deleted, matches.
_PICK = (
    "WITH picked AS ("
    "SELECT r.id FROM relationships r JOIN assets a ON a.id = r.subject_asset_id "
    "WHERE a.source_id = %(source)s "
    "UNION SELECT r.id FROM relationships r JOIN assets a ON a.id = r.object_asset_id "
    "WHERE a.source_id = %(source)s "
    "UNION SELECT r.id FROM relationships r JOIN assets a "
    "ON r.object_key = 'url:' || a.canonical_url WHERE a.source_id = %(source)s "
    "UNION SELECT r.id FROM relationships r JOIN relationships d ON d.object_key = r.object_key "
    "AND d.predicate = 'defines' JOIN assets a ON a.id = d.subject_asset_id "
    "WHERE a.source_id = %(source)s "
    "AND (r.object_key LIKE 'maven:%%' OR r.object_key LIKE 'scip:%%') "
    "UNION SELECT r.id FROM relationships r JOIN assets a "
    "ON r.object_key = 'issue:' || split_part(a.path, '/', 2) "
    "AND a.path = split_part(a.path, '/', 1) || '/' || split_part(a.path, '/', 2) "
    f"JOIN sources s ON s.id = a.source_id AND s.connector_type IN {JIRA_TYPES} "
    "WHERE a.source_id = %(source)s "
    "UNION SELECT r.id FROM relationships r JOIN assets a "
    "ON r.object_key = 'github:' || lower(split_part(a.path, '/', 1) || '/' "
    "|| split_part(a.path, '/', 2)) || '#' || split_part(a.path, '/', 4) "
    "AND lower(split_part(a.path, '/', 3)) IN ('issues', 'pull') "
    "AND split_part(a.path, '/', 5) = '' "
    "JOIN sources s ON s.id = a.source_id AND s.connector_type = 'github' "
    "WHERE a.source_id = %(source)s) "
    "SELECT id FROM picked WHERE %(after)s::uuid IS NULL OR id > %(after)s "
    "ORDER BY id LIMIT %(limit)s"
)

_LOCK = "SELECT id FROM relationships WHERE id = ANY(%s) ORDER BY id FOR UPDATE"

# Current, live evidence of method {method}, for the definers of a key.
_DEFINERS = (
    "SELECT p.id, l.id FROM page p "
    "JOIN relationships d ON d.object_key = p.object_key AND d.predicate = 'defines' "
    "JOIN live l ON l.id = d.subject_asset_id "
    "JOIN relationship_evidence e ON e.relationship_id = d.id AND e.evidence_asset_id = l.id "
    "AND e.evidence_revision_id = l.revision_id AND e.method = '{method}' "
    "WHERE p.object_key LIKE '{prefix}:%%'"
)

# The same collection as the subject (null matching null).
_HERE = "l.source_id = p.source_id AND l.collection_id IS NOT DISTINCT FROM p.collection_id"

_RESOLVE = (
    "WITH page AS (SELECT r.id, r.subject_asset_id AS subject, r.object_key, a.source_id, "
    "a.collection_id, a.path AS location, r.predicate <> 'defines' AS wanted "
    "FROM relationships r JOIN assets a ON a.id = r.subject_asset_id "
    "WHERE r.id = ANY(%(ids)s) AND r.predicate <> 'related_to' "
    "AND split_part(r.object_key, ':', 1) = ANY(ARRAY['url', 'loc', 'path', 'openapi', 'wiki', "
    "'issue', 'github', 'maven', 'sql', 'scip'])), "
    "live AS NOT MATERIALIZED (SELECT a.id, a.source_id, a.collection_id, a.path, a.title, "
    "a.canonical_url, "
    "s.connector_type, s.enabled, v.id AS revision_id FROM assets a "
    "JOIN sources s ON s.id = a.source_id "
    "JOIN asset_revisions v ON v.id = a.current_revision_id AND v.asset_id = a.id "
    "AND v.crawl_status = 'fetched' WHERE a.deleted_at IS NULL), "
    "exact AS (SELECT p.id AS rid, l.id AS aid FROM page p JOIN live l "
    f"ON {_HERE} AND l.path = substr(p.object_key, 6) WHERE p.object_key LIKE 'path:%%'), "
    "cand (rid, aid) AS ("
    "SELECT p.id, l.id FROM page p JOIN live l ON l.canonical_url = substr(p.object_key, 5) "
    "WHERE p.object_key LIKE 'url:%%' "
    "UNION ALL SELECT p.id, l.id FROM page p JOIN live l "
    f"ON {_HERE} AND l.path = substr(p.object_key, 5) WHERE p.object_key LIKE 'loc:%%' "
    "UNION ALL SELECT rid, aid FROM exact "
    # Only without an exact match: the path under a proper ancestor directory of the subject.
    "UNION ALL SELECT p.id, l.id FROM page p "
    "CROSS JOIN LATERAL generate_series(1, cardinality(string_to_array(p.location, '/')) - 1) "
    "AS n JOIN live l ON "
    f"{_HERE} AND l.path = array_to_string((string_to_array(p.location, '/'))[1:n], '/') "
    "|| '/' || substr(p.object_key, 6) WHERE p.object_key LIKE 'path:%%' "
    "AND NOT EXISTS (SELECT 1 FROM exact x WHERE x.rid = p.id) "
    "UNION ALL SELECT p.id, l.id FROM page p JOIN live l "
    f"ON {_HERE} AND l.path = split_part(substr(p.object_key, 9), '#', 1) "
    "WHERE p.object_key LIKE 'openapi:%%' "
    "UNION ALL SELECT p.id, l.id FROM page p JOIN live l "
    f"ON {_HERE} AND l.title = substr(p.object_key, 6) WHERE p.object_key LIKE 'wiki:%%' "
    # An issue of a disabled source is no candidate: the other source's issue is linked.
    "UNION ALL SELECT p.id, l.id FROM page p JOIN live l ON l.enabled "
    f"AND l.connector_type IN {JIRA_TYPES} "
    "AND l.path = split_part(substr(p.object_key, 7), '-', 1) || '/' || substr(p.object_key, 7) "
    "WHERE p.object_key LIKE 'issue:%%' "
    "UNION ALL SELECT p.id, l.id FROM page p JOIN live l ON l.connector_type = 'github' "
    "AND lower(l.path) IN ("
    "split_part(substr(p.object_key, 8), '#', 1) || '/issues/' "
    "|| split_part(substr(p.object_key, 8), '#', 2), "
    "split_part(substr(p.object_key, 8), '#', 1) || '/pull/' "
    "|| split_part(substr(p.object_key, 8), '#', 2)) WHERE p.object_key LIKE 'github:%%' "
    f"UNION ALL {_DEFINERS.format(method='maven_pom', prefix='maven')} "
    f"UNION ALL {_DEFINERS.format(method='sql_migration', prefix='sql')} "
    f"AND {_HERE} "
    f"UNION ALL {_DEFINERS.format(method='scip', prefix='scip')}), "
    "chosen AS (SELECT p.id, CASE WHEN p.wanted AND count(DISTINCT c.aid) = 1 "
    "AND min(c.aid::text) <> p.subject::text THEN min(c.aid::text)::uuid END AS target "
    "FROM page p LEFT JOIN cand c ON c.rid = p.id GROUP BY p.id, p.subject, p.wanted) "
    "UPDATE relationships r SET object_asset_id = chosen.target FROM chosen "
    "WHERE r.id = chosen.id AND r.object_asset_id IS DISTINCT FROM chosen.target"
)


async def _page(conn: AConn, source_id: UUID, after: UUID | None) -> list[UUID]:
    params = {"source": source_id, "after": after, "limit": RESOLVE_PAGE}
    async with conn.transaction():
        cursor = await conn.execute(_PICK, params)
        return [row[0] for row in await cursor.fetchall()]


async def resolve_page(conn: AConn, ids: list[UUID]) -> int:
    """Resolve the relationships ``ids``; the number whose object changed."""
    for _ in range(MAX_ATTEMPTS):
        try:
            async with conn.transaction():
                await conn.execute(_LOCK, (ids,))
                cursor = await conn.execute(_RESOLVE, {"ids": ids})
                return cursor.rowcount
        except RETRYABLE:
            continue
    raise StoreBusy("the resolution lost its race too often")


async def resolve_source(conn: AConn, source_id: UUID) -> int:
    """Resolve every relationship a run of the source concerns; the number changed."""
    changed = 0
    after: UUID | None = None
    while ids := await _page(conn, source_id, after):
        changed += await resolve_page(conn, ids)
        after = ids[-1]
    return changed
