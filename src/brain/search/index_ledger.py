"""The SQL of the index job: the ledger ``search_index_entries`` and what is pending in it.

Every function takes an open connection and runs in one short transaction of its own, so the job
holds no transaction while it loads, embeds or writes to OpenSearch. Nothing here reads permission
facts: the terms come from ``brain.permissions.index_terms``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

Conn = psycopg.AsyncConnection[Any]

_LINK_CHANGED = "(l.outcome, l.extraction_id) IS DISTINCT FROM (e.link_outcome, e.extraction_id)"
# The digest of the metadata every chunk carries; the separator is a ``bytea`` NUL byte.
_DIGEST = (
    "sha256(convert_to(coalesce(a.title, ''), 'UTF8') || '\\x00'::bytea || "
    "convert_to(a.path, 'UTF8'))"
)
# A rewrite writes the content again; any other difference only refreshes the permission fields.
# Evidence that went away is a rewrite too: a partial update cannot remove a field.
_REWRITE = (
    "(e.asset_id IS NULL OR e.revision_id <> r.id OR "
    f"{_LINK_CHANGED} OR e.meta_digest <> {_DIGEST} OR e.index_name <> %(index)s "
    "OR (e.evidence_id IS NOT NULL AND a.current_evidence_id IS NULL))"
)
_PENDING = (
    f"SELECT a.id, r.id, a.title, a.path, l.outcome, l.extraction_id, {_DIGEST}, "
    f"coalesce(e.chunks, 0), {_REWRITE} "
    "FROM assets a JOIN sources s ON s.id = a.source_id AND s.enabled "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "LEFT JOIN revision_extractions l ON l.revision_id = r.id "
    "LEFT JOIN search_index_entries e ON e.asset_id = a.id "
    "WHERE a.source_id = %(source)s AND a.deleted_at IS NULL "
    "AND (%(after)s::uuid IS NULL OR a.id > %(after)s::uuid) "
    f"AND ({_REWRITE} OR e.evidence_id IS DISTINCT FROM a.current_evidence_id "
    "OR e.terms_layout <> %(layout)s OR NOT e.compared) "
    "ORDER BY a.id LIMIT %(limit)s"
)
# Not those that are written again anyway.
_UNCOMPARED = (
    "SELECT a.id, e.revision_id, e.extraction_id, e.evidence_id, a.title, a.path, e.chunks "
    "FROM search_index_entries e JOIN assets a ON a.id = e.asset_id "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "LEFT JOIN revision_extractions l ON l.revision_id = r.id "
    "WHERE e.source_id = %(source)s AND NOT e.compared AND a.deleted_at IS NULL "
    f"AND (%(after)s::uuid IS NULL OR a.id > %(after)s::uuid) AND NOT {_REWRITE} "
    "ORDER BY a.id LIMIT %(limit)s"
)
_LEAVING = (
    "SELECT e.asset_id, e.chunks FROM search_index_entries e "
    "JOIN assets a ON a.id = e.asset_id "
    "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "WHERE e.source_id = %(source)s "
    "AND (a.deleted_at IS NOT NULL OR r.crawl_status IS DISTINCT FROM 'fetched') "
    "AND (%(after)s::uuid IS NULL OR e.asset_id > %(after)s::uuid) "
    "ORDER BY e.asset_id LIMIT %(limit)s"
)
_ENTRIES = (
    "SELECT asset_id, chunks FROM search_index_entries WHERE source_id = %(source)s "
    "AND (%(after)s::uuid IS NULL OR asset_id > %(after)s::uuid) "
    "ORDER BY asset_id LIMIT %(limit)s"
)
_ENABLED = "SELECT id, connector_type FROM sources WHERE enabled ORDER BY id"
_TOTALS = (
    "SELECT count(*), coalesce(sum(chunks), 0)::bigint FROM search_index_entries "
    "WHERE index_name = %(index)s"
)
_UPSERT = (
    "INSERT INTO search_index_entries (asset_id, source_id, revision_id, link_outcome, "
    "extraction_id, evidence_id, meta_digest, terms_layout, index_name, chunks, reason, "
    "indexed_at, compared) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true) "
    "ON CONFLICT (asset_id) DO UPDATE SET source_id = excluded.source_id, "
    "revision_id = excluded.revision_id, link_outcome = excluded.link_outcome, "
    "extraction_id = excluded.extraction_id, evidence_id = excluded.evidence_id, "
    "meta_digest = excluded.meta_digest, terms_layout = excluded.terms_layout, "
    "index_name = excluded.index_name, chunks = excluded.chunks, reason = excluded.reason, "
    "indexed_at = excluded.indexed_at, compared = excluded.compared"
)
_MARK = "UPDATE search_index_entries SET index_name = '' WHERE asset_id = ANY(%s)"


@dataclass(frozen=True, slots=True, repr=False)
class Pending:
    asset_id: UUID
    revision_id: UUID
    title: str | None
    path: str
    link_outcome: str | None
    extraction_id: UUID | None
    meta_digest: bytes
    chunks: int  # of the entry, 0 without one
    rewrite: bool


@dataclass(frozen=True, slots=True)
class Indexed:
    """An entry's asset and how many documents it has."""

    asset_id: UUID
    chunks: int


@dataclass(frozen=True, slots=True, repr=False)
class Uncompared:
    """What the documents of an entry have to say; the title and the path are the catalog's."""

    asset_id: UUID
    revision_id: UUID
    extraction_id: UUID | None
    evidence_id: UUID | None
    title: str | None
    path: str
    chunks: int


async def _rows(conn: Conn, sql: str, params: Mapping[str, object]) -> list[tuple[Any, ...]]:
    async with conn.transaction():
        cursor = await conn.execute(sql.encode(), params)
        return await cursor.fetchall()


async def source_type(conn: Conn, source_id: UUID) -> str | None:
    """The connector type of an enabled source; ``None`` for a disabled or unknown one."""
    found = await _rows(
        conn,
        "SELECT connector_type FROM sources WHERE id = %(source)s AND enabled",
        {"source": source_id},
    )
    return str(found[0][0]) if found else None


async def enabled_sources(conn: Conn) -> list[tuple[UUID, str]]:
    """``(id, connector type)`` of every enabled source, ordered by id."""
    return [(row[0], str(row[1])) for row in await _rows(conn, _ENABLED, {})]


async def totals(conn: Conn, index: str) -> tuple[int, int]:
    """How many entries name ``index``, and the sum of their documents."""
    items, documents = (await _rows(conn, _TOTALS, {"index": index}))[0]
    return int(items), int(documents)


async def source_documents(conn: Conn, source_id: UUID) -> int:
    """How many documents the entries of the source describe."""
    found = await _rows(
        conn,
        "SELECT coalesce(sum(chunks), 0)::bigint FROM search_index_entries "
        "WHERE source_id = %(source)s",
        {"source": source_id},
    )
    return int(found[0][0])


async def next_version(conn: Conn, asset_ids: list[UUID]) -> int:
    """The version of one bulk call that writes or deletes whole documents of these assets
    (``docs/work/M12-75.md`` decision 2). ``conn`` is the one that holds the locks: whoever holds
    them next takes a higher number.

    Their entries are marked with it, and :func:`save` ends the mark. A job that loses its session
    leaves it, so the next one writes these documents again, whatever the catalog says by then.
    Both are committed when this returns: a caller with a transaction of its own is refused."""
    if conn.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR):
        raise psycopg.ProgrammingError("the version of a bulk call is taken outside a transaction")
    async with conn.transaction():
        if asset_ids:
            await conn.execute(_MARK, (asset_ids,))
        cursor = await conn.execute("SELECT nextval('search_index_writes_seq')")
        row = await cursor.fetchone()
    assert row is not None  # one value
    return int(row[0])


async def mark_stale(conn: Conn, source_id: UUID) -> None:
    """Make every entry of the source name no index, so that its asset is written again. In the
    caller's transaction, if it has one."""
    async with conn.transaction():
        await conn.execute(
            "UPDATE search_index_entries SET index_name = '' WHERE source_id = %s", (source_id,)
        )


async def chunk_counts(conn: Conn, source_id: UUID, asset_ids: list[UUID]) -> dict[UUID, int]:
    """The documents the entry of each of these assets of the source describes, if it has one."""
    rows = await _rows(
        conn,
        "SELECT asset_id, chunks FROM search_index_entries "
        "WHERE source_id = %(source)s AND asset_id = ANY(%(assets)s)",
        {"source": source_id, "assets": asset_ids},
    )
    return {row[0]: int(row[1]) for row in rows}


async def forget_other_indexes(conn: Conn, index: str) -> None:
    """Delete every entry that does not name ``index``."""
    async with conn.transaction():
        await conn.execute("DELETE FROM search_index_entries WHERE index_name <> %s", (index,))


async def pending_page(
    conn: Conn, source_id: UUID, after: UUID | None, *, index: str, layout: str, limit: int
) -> list[Pending]:
    """Live assets with a current fetched revision whose entry differs from the catalog."""
    params = {
        "source": source_id,
        "after": after,
        "index": index,
        "layout": layout,
        "limit": limit,
    }
    return [Pending(*row) for row in await _rows(conn, _PENDING, params)]


async def uncompared_page(
    conn: Conn, source_id: UUID, after: UUID | None, *, index: str, limit: int
) -> list[Uncompared]:
    """Entries that were never compared with their documents and are not to be written again."""
    params = {"source": source_id, "after": after, "index": index, "limit": limit}
    return [Uncompared(*row) for row in await _rows(conn, _UNCOMPARED, params)]


async def compared(conn: Conn, right: list[UUID], wrong: list[UUID]) -> None:
    """The documents of ``right`` are what their entries say; ``wrong`` is written again."""
    async with conn.transaction():
        await conn.execute(
            "UPDATE search_index_entries SET compared = true WHERE asset_id = ANY(%s)", (right,)
        )
        await conn.execute(_MARK, (wrong,))


async def leaving_page(
    conn: Conn, source_id: UUID, after: UUID | None, limit: int
) -> list[Indexed]:
    """Entries whose asset is deleted or whose current revision is not fetched."""
    params = {"source": source_id, "after": after, "limit": limit}
    return [Indexed(*row) for row in await _rows(conn, _LEAVING, params)]


async def entry_page(conn: Conn, source_id: UUID, after: UUID | None, limit: int) -> list[Indexed]:
    params = {"source": source_id, "after": after, "limit": limit}
    return [Indexed(*row) for row in await _rows(conn, _ENTRIES, params)]


async def save(conn: Conn, upserts: list[tuple[object, ...]], removed: list[UUID]) -> None:
    """Write and delete entries in one transaction; rows are the columns of ``_UPSERT``."""
    async with conn.transaction(), conn.cursor() as cursor:
        if upserts:
            await cursor.executemany(_UPSERT.encode(), upserts)
        if removed:
            await cursor.execute(
                "DELETE FROM search_index_entries WHERE asset_id = ANY(%s)", (removed,)
            )


async def refreshed(conn: Conn, rows: list[tuple[UUID | None, str, object, UUID]]) -> None:
    """``(evidence_id, terms_layout, indexed_at, asset_id)`` of entries whose fields were
    updated."""
    async with conn.transaction(), conn.cursor() as cursor:
        await cursor.executemany(
            "UPDATE search_index_entries SET evidence_id = %s, terms_layout = %s, "
            "indexed_at = %s WHERE asset_id = %s",
            rows,
        )
