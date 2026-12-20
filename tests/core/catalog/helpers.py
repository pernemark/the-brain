"""Synthetic fixtures for the catalog tests: raw inserts and a violation assertion."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

Conn = psycopg.Connection[tuple[object, ...]]


def sha(label: str) -> str:
    """A lower-case hex SHA-256 of a synthetic label."""
    return hashlib.sha256(label.encode()).hexdigest()


def past(minutes: int = 5) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


def scalar(conn: Conn, query: str, params: tuple[Any, ...] = ()) -> Any:
    row = conn.execute(query.encode(), params).fetchone()
    assert row is not None
    return row[0]


def new_source(conn: Conn, name: str | None = None) -> UUID:
    return UUID(
        str(
            scalar(
                conn,
                "INSERT INTO sources (connector_type, name) VALUES ('fake', %s) RETURNING id",
                (name or f"source-{uuid4()}",),
            )
        )
    )


def new_collection(conn: Conn, source_id: UUID, external_id: str = "c1") -> UUID:
    return UUID(
        str(
            scalar(
                conn,
                "INSERT INTO collections (source_id, external_id, name) VALUES (%s, %s, 'c') "
                "RETURNING id",
                (source_id, external_id),
            )
        )
    )


def new_asset(
    conn: Conn, source_id: UUID, external_id: str = "a1", collection_id: UUID | None = None
) -> UUID:
    return UUID(
        str(
            scalar(
                conn,
                "INSERT INTO assets (source_id, collection_id, external_id, path) "
                "VALUES (%s, %s, %s, 'docs/a.md') RETURNING id",
                (source_id, collection_id, external_id),
            )
        )
    )


def new_revision(conn: Conn, asset_id: UUID, source_revision: str = "r1") -> UUID:
    return UUID(
        str(
            scalar(
                conn,
                "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, "
                "crawl_status) VALUES (%s, %s, %s, 'fetched') RETURNING id",
                (asset_id, source_revision, sha(source_revision)),
            )
        )
    )


def new_change(conn: Conn, asset_id: UUID, key: str = "k1", kind: str = "added") -> UUID:
    return UUID(
        str(
            scalar(
                conn,
                "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, %s, %s) "
                "RETURNING id",
                (asset_id, kind, key),
            )
        )
    )


def new_evidence(conn: Conn, asset_id: UUID) -> UUID:
    return UUID(
        str(
            scalar(
                conn,
                "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
                "VALUES (%s, 'known', ARRAY['public'], now()) RETURNING id",
                (asset_id,),
            )
        )
    )


def violates(conn: Conn, constraint: str, query: str, params: tuple[Any, ...] = ()) -> None:
    """Run ``query`` and require it to fail on exactly the named constraint (rolled back)."""
    with pytest.raises(psycopg.errors.Error) as info, conn.transaction():
        conn.execute(query.encode(), params)
    assert info.value.diag.constraint_name == constraint, info.value.diag.constraint_name
