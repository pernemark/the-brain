"""A synthetic source with everything a removal must keep, and what the removal tests read back."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core.catalog import assets, sources
from brain.core.catalog.secret_bindings import bind
from brain.core.secret_binding_policy import config_digest

AConn = psycopg.AsyncConnection[Any]
CONFIG: dict[str, Any] = {"base_url": "https://source.invalid/api", "credential_ref": "a_token"}
WAIT = 20.0


async def bind_it(conn: AConn, source: sources.Source, *names: str) -> None:
    await bind(
        conn,
        source.id,
        list(names or ("a_token",)),
        expected_config_digest=config_digest(source.connector_type, source.config),
        settings_named=None,
    )


async def make_source(conn: AConn, *, bound: bool = True) -> sources.Source:
    """An enabled source with a binding, an asset, runs and a checkpoint."""
    source = await sources.upsert(
        conn,
        name=f"removal-{uuid4()}",
        connector_type="fake",
        config=CONFIG,
        schedule="*/5 * * * *",
        reconcile_schedule="0 3 * * *",
    )
    if bound:
        await bind_it(conn, source)
    await add_asset(conn, source.id)
    await conn.execute(
        "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status, counts) VALUES "
        "(%s, 'backfill', now(), now(), 'succeeded', '{\"added\": 1}')",
        (source.id,),
    )
    await conn.execute(
        "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) "
        "VALUES (%s, '\"7\"', now())",
        (source.id,),
    )
    return source


async def add_asset(conn: AConn, source_id: UUID) -> UUID:
    external_id = f"item-{uuid4()}"
    applied = await assets.apply_change(
        conn, assets.Change(source_id, external_id, "added", f"k-{uuid4()}", path="docs/a.md")
    )
    assert applied.asset_id is not None
    return applied.asset_id


async def one(conn: AConn, query: str, *params: Any) -> tuple[Any, ...]:
    cursor = await conn.execute(query.encode(), params)
    row = await cursor.fetchone()
    assert row is not None
    return tuple(row)


async def state(conn: AConn, source_id: UUID) -> tuple[bool, bool, bool]:
    """(enabled, removed, bound) as stored."""
    enabled, removed, bound = await one(
        conn,
        "SELECT enabled, removed_at IS NOT NULL, EXISTS (SELECT 1 FROM source_secret_bindings b "
        "WHERE b.source_id = s.id) FROM sources s WHERE id = %s",
        source_id,
    )
    return enabled, removed, bound


async def kept(conn: AConn, source_id: UUID) -> list[str]:
    """The text of everything a removal keeps: configuration, names, schedules, assets, runs."""
    found: list[str] = []
    for query in (
        "SELECT ROW(name, connector_type, config, schedule, reconcile_schedule, created_at)::text "
        "FROM sources WHERE id = %s",
        "SELECT a::text FROM assets a WHERE source_id = %s ORDER BY id",
        "SELECT c::text FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s ORDER BY c.seq",
        "SELECT r::text FROM sync_runs r WHERE source_id = %s ORDER BY id",
        "SELECT c::text FROM sync_checkpoints c WHERE source_id = %s",
    ):
        cursor = await conn.execute(query.encode(), (source_id,))
        rows = [str(row[0]) for row in await cursor.fetchall()]
        assert rows, "the seed left nothing to compare"
        found += rows
    return found


async def until_blocked(observer: AConn, waiting: AConn, holding: AConn) -> None:
    """Return once ``waiting`` waits for a lock that ``holding`` holds (the server says so)."""
    query = "SELECT pg_blocking_pids(%s)"
    async with asyncio.timeout(WAIT):
        while True:
            (pids,) = await one(observer, query, waiting.info.backend_pid)
            if holding.info.backend_pid in pids:
                return


@asynccontextmanager
async def open_connections(url: str, count: int) -> AsyncIterator[list[AConn]]:
    opened: list[AConn] = []
    try:
        for _ in range(count):
            opened.append(await psycopg.AsyncConnection.connect(url, autocommit=True))
        yield opened
    finally:
        for conn in opened:
            await conn.close()
