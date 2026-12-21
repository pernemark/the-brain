"""Synthetic fixtures for the permission tests: subjects, facts, and catalog rows on PostgreSQL."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core.catalog import assets, evidence, sources
from brain.core.principals import Subject, parse_principal
from brain.permissions.permission_policy import AssetFacts, Freshness
from brain.permissions.scope_policy import EffectiveScope

AConn = psycopg.AsyncConnection[Any]
P = parse_principal
DAY = 86_400
FRESHNESS = Freshness(DAY)
# A fixed instant for the pure tests; DB tests use the real clock (evidence.record refuses the
# future).
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def user(identity: str = "alice", *principals: str) -> Subject:
    return Subject("user", identity, [P(value) for value in principals])


def service(name: str = "indexer", *principals: str) -> Subject:
    return Subject("service", name, [P(value) for value in principals])


def scope(*source_ids: UUID, principals: Subject | None = None) -> EffectiveScope:
    held = frozenset() if principals is None else principals.principals
    return EffectiveScope(frozenset(source_ids), held, narrowed=False)


def facts(
    source_id: UUID,
    *,
    principals: Sequence[str] | None = ("github:team/x",),
    status: str | None = "known",
    age: timedelta = timedelta(minutes=5),
    now: datetime = NOW,
    deleted: bool = False,
    enabled: bool = True,
    evidence_id: UUID | None = None,
    connector_type: str = "fake",
    read_at: datetime | None = None,
) -> AssetFacts:
    """Facts of a live asset with fresh ``known`` evidence unless told otherwise."""
    has_evidence = status is not None
    return AssetFacts(
        asset_id=uuid4(),
        source_id=source_id,
        connector_type=connector_type,
        source_enabled=enabled,
        deleted=deleted,
        evidence_id=(evidence_id or uuid4()) if has_evidence else None,
        status=status,
        principals=tuple(principals) if has_evidence and principals is not None else None,
        read_at=(read_at or now - age) if has_evidence else None,
    )


async def new_source(conn: AConn, *, connector_type: str = "fake", enabled: bool = True) -> UUID:
    created = await sources.upsert(
        conn, name=f"source-{uuid4()}", connector_type=connector_type, enabled=enabled
    )
    return created.id


async def set_enabled(conn: AConn, source_id: UUID, enabled: bool) -> None:
    await conn.execute("UPDATE sources SET enabled = %s WHERE id = %s", (enabled, source_id))


async def new_asset(conn: AConn, source_id: UUID, *, kind: str = "added") -> UUID:
    external_id = f"item-{uuid4()}"
    change = assets.Change(
        source_id=source_id,
        external_id=external_id,
        kind=kind,
        change_key=f"k-{uuid4()}",
        path=external_id,
    )
    applied = await assets.apply_change(conn, change)
    assert applied.asset_id is not None
    return applied.asset_id


async def change(conn: AConn, source_id: UUID, asset_id: UUID, kind: str) -> None:
    cursor = await conn.execute("SELECT external_id, path FROM assets WHERE id = %s", (asset_id,))
    row = await cursor.fetchone()
    assert row is not None
    await assets.apply_change(
        conn,
        assets.Change(
            source_id=source_id,
            external_id=row[0],
            kind=kind,
            change_key=f"k-{uuid4()}",
            path=row[1],
        ),
    )


async def grant(
    conn: AConn,
    asset_id: UUID,
    principals: Sequence[str],
    *,
    status: str = "known",
    read_at: datetime | None = None,
) -> UUID:
    """Record evidence through the write path (``evidence.record``); returns its id."""
    when = read_at or datetime.now(UTC) - timedelta(seconds=1)
    recorded = await evidence.record(conn, asset_id, status, list(principals), when)
    return recorded.id


async def raw_grant(conn: AConn, asset_id: UUID, principals: Sequence[str]) -> UUID:
    """Store ``known`` evidence around the write path (for platform principals, which
    ``evidence.record`` refuses) and make it current."""
    cursor = await conn.execute(
        "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "VALUES (%s, 'known', %s, now() - interval '1 second') RETURNING id",
        (asset_id, list(principals)),
    )
    row = await cursor.fetchone()
    assert row is not None
    await conn.execute(
        "UPDATE assets SET current_evidence_id = %s WHERE id = %s", (row[0], asset_id)
    )
    return UUID(str(row[0]))


async def read_facts(conn: AConn, asset_id: UUID) -> AssetFacts:
    """The facts as the test reads them itself, independently of the evaluator's query."""
    cursor = await conn.execute(
        "SELECT a.source_id, s.connector_type, s.enabled, a.deleted_at IS NOT NULL, "
        "a.current_evidence_id FROM assets a JOIN sources s ON s.id = a.source_id "
        "WHERE a.id = %s",
        (asset_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    status = principals = read_at = None
    if row[4] is not None:
        cursor = await conn.execute(
            "SELECT status, principals, read_at FROM permission_evidence WHERE id = %s", (row[4],)
        )
        ev = await cursor.fetchone()
        assert ev is not None
        status, principals, read_at = ev[0], tuple(ev[1]), ev[2]
    return AssetFacts(asset_id, row[0], row[1], row[2], row[3], row[4], status, principals, read_at)
