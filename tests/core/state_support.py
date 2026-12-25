"""A large source written with one statement per table, for the tests of the reads of its state
(``docs/work/M12-70.md``). Synthetic data only."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core.catalog import sources

AConn = psycopg.AsyncConnection[Any]


async def new_source(conn: AConn) -> UUID:
    return (await sources.upsert(conn, name=f"source-{uuid4()}", connector_type="fake")).id


def _escaped(where: str) -> str:
    return where.replace("%", "%%")


async def assets(
    conn: AConn,
    source_id: UUID,
    prefix: str,
    count: int,
    *,
    deleted: bool = False,
    length: int = 0,
) -> None:
    """``count`` assets ``<prefix>000000`` and so on. With ``length`` the external id and the path
    are that long."""
    if not count:
        return
    await conn.execute(
        "INSERT INTO assets (source_id, external_id, path, deleted_at) "
        "SELECT %s, n, n, CASE WHEN %s THEN now() END FROM ("
        " SELECT rpad(%s || lpad(i::text, 6, '0'), %s, 'p') AS n "
        " FROM generate_series(0, %s - 1) i) named",
        (source_id, deleted, prefix, max(length, len(prefix) + 6), count),
    )


async def changes(conn: AConn, source_id: UUID, kind: str, key: str, where: str = "TRUE") -> None:
    await conn.execute(
        (
            "INSERT INTO asset_changes (asset_id, kind, change_key) "
            f"SELECT a.id, %s, %s FROM assets a WHERE a.source_id = %s AND ({_escaped(where)})"
        ).encode(),
        (kind, key, source_id),
    )


async def revisions(conn: AConn, source_id: UUID, where: str = "TRUE") -> None:
    await conn.execute(
        (
            "WITH made AS (INSERT INTO asset_revisions (asset_id, source_revision, content_hash, "
            "crawl_status) SELECT a.id, 'r1', repeat('a', 64), 'fetched' FROM assets a "
            f"WHERE a.source_id = %s AND ({_escaped(where)}) RETURNING id, asset_id) "
            "UPDATE assets SET current_revision_id = made.id FROM made "
            "WHERE assets.id = made.asset_id"
        ).encode(),
        (source_id,),
    )


async def evidence(conn: AConn, source_id: UUID, where: str = "TRUE") -> None:
    """Current evidence for each asset that ``where`` takes: known, unknown and error in turn."""
    await conn.execute(
        (
            "WITH made AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
            "SELECT s.id, s.status, CASE WHEN s.status = 'known' THEN ARRAY['fake:group/g'] "
            "ELSE '{}' END, now() - s.n * interval '1 second' FROM ("
            " SELECT id, row_number() OVER () AS n, "
            " (ARRAY['known', 'unknown', 'error'])[1 + (row_number() OVER ()) %% 3] AS status "
            f" FROM assets WHERE source_id = %s AND ({_escaped(where)})) s "
            "RETURNING id, asset_id) "
            "UPDATE assets SET current_evidence_id = made.id FROM made "
            "WHERE assets.id = made.asset_id"
        ).encode(),
        (source_id,),
    )
