"""Assets and the change log: ``apply_change`` records what a source reports, once (spec D8, D13).

An asset is ``(source_id, external_id)``. Each observed event carries a ``change_key`` that
identifies it; applying the same key again changes nothing. Everything one change does (the asset,
its revision, the deletion mark, the log row) happens in one transaction, with the asset row locked,
so concurrent applications for one asset are serialised.

Effective kinds, by what the catalog already holds:

* unknown asset, any kind but ``deleted``: ``added`` (the asset is created; ``path`` is required);
* live asset and a ``path`` that differs: ``renamed`` (id and revisions are kept), whatever kind
  the source reported; otherwise ``changed``;
* deleted asset and a non-``deleted`` change: ``restored`` (``deleted_at`` is cleared);
* ``deleted`` for a live asset: ``deleted`` (``deleted_at`` set in the same transaction);
* ``deleted`` for an unknown or already deleted asset: nothing to record, ``applied`` is False.

This module decides nothing about who may see content; the deletion mark is data for
``brain.permissions`` (ADR 0003, D5).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import revisions
from brain.core.catalog.errors import InvalidInput, UnknownAsset
from brain.core.catalog.revisions import RevisionInput

REPORTED_KINDS = ("added", "changed", "renamed", "deleted")


@dataclass(frozen=True)
class Change:
    """One event a source reported. ``change_key`` identifies the event (a commit, an event id)."""

    source_id: UUID
    external_id: str
    kind: str
    change_key: str
    path: str | None = None
    title: str | None = None
    canonical_url: str | None = None
    collection_id: UUID | None = None
    revision: RevisionInput | None = None
    source_revision: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in REPORTED_KINDS:
            raise InvalidInput("unknown change kind")
        if not self.external_id.strip() or not self.change_key.strip():
            raise InvalidInput("external id and change key must not be blank")
        if self.path is not None and not self.path.strip():
            raise InvalidInput("path must not be blank")
        if self.kind == "renamed" and self.path is None:
            raise InvalidInput("a rename needs the new path")
        if self.kind == "deleted" and self.revision is not None:
            raise InvalidInput("a deletion carries no revision")
        if self.revision and self.source_revision not in (None, self.revision.source_revision):
            raise InvalidInput("source_revision differs from the revision's")


@dataclass(frozen=True)
class AppliedChange:
    """``applied`` is False for a replayed key or a deletion with nothing to delete."""

    applied: bool
    asset_id: UUID | None
    change_id: UUID | None
    kind: str | None
    revision_id: UUID | None


@dataclass(frozen=True)
class _Locked:
    id: UUID
    path: str
    deleted: bool
    created: bool


async def _lock(conn: psycopg.AsyncConnection[Any], change: Change) -> _Locked | None:
    """Create the asset when the source reports it for the first time, and lock its row."""
    created = False
    if change.kind != "deleted":
        if change.path is None:
            # Only a new asset needs a path; the insert below fails the NOT NULL for it.
            cursor = await conn.execute(
                "SELECT 1 FROM assets WHERE source_id = %s AND external_id = %s",
                (change.source_id, change.external_id),
            )
            if await cursor.fetchone() is None:
                raise InvalidInput("a new asset needs a path")
        else:
            cursor = await conn.execute(
                "INSERT INTO assets (source_id, collection_id, external_id, path, title, "
                "canonical_url) VALUES (%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (source_id, external_id) DO NOTHING RETURNING id",
                (
                    change.source_id,
                    change.collection_id,
                    change.external_id,
                    change.path,
                    change.title,
                    change.canonical_url,
                ),
            )
            created = await cursor.fetchone() is not None
    cursor = await conn.execute(
        "SELECT id, path, deleted_at IS NOT NULL FROM assets "
        "WHERE source_id = %s AND external_id = %s FOR UPDATE",
        (change.source_id, change.external_id),
    )
    row = await cursor.fetchone()
    return None if row is None else _Locked(UUID(str(row[0])), row[1], row[2], created)


def _effective_kind(change: Change, asset: _Locked) -> tuple[str, str | None, str | None]:
    """The kind to log with its old and new path."""
    renamed = change.path is not None and change.path != asset.path
    if asset.created:
        return "added", None, change.path
    if asset.deleted:
        return "restored", asset.path, change.path or asset.path
    if change.kind == "deleted":
        return "deleted", asset.path, None
    if renamed:
        return "renamed", asset.path, change.path
    return "changed", None, None


async def apply_change(conn: psycopg.AsyncConnection[Any], change: Change) -> AppliedChange:
    """Apply one reported change, once per ``(asset, change_key)``, in one transaction."""
    async with conn.transaction():
        asset = await _lock(conn, change)
        if asset is None:  # a deletion of something never seen
            return AppliedChange(False, None, None, None, None)
        cursor = await conn.execute(
            "SELECT c.id, c.kind, a.current_revision_id FROM asset_changes c "
            "JOIN assets a ON a.id = c.asset_id WHERE c.asset_id = %s AND c.change_key = %s",
            (asset.id, change.change_key),
        )
        seen = await cursor.fetchone()
        if seen is not None:
            return AppliedChange(False, asset.id, UUID(str(seen[0])), seen[1], seen[2])
        if change.kind == "deleted" and asset.deleted:
            return AppliedChange(False, asset.id, None, None, None)
        kind, old_path, new_path = _effective_kind(change, asset)
        revision_id = None
        if change.revision is not None:
            revision_id = await revisions.record(conn, asset.id, change.revision)
        # A deletion changes nothing but the mark; the other kinds may carry new metadata.
        fields = (
            (None,) * 4
            if kind == "deleted"
            else (
                change.path,
                change.title,
                change.canonical_url,
                change.collection_id,
            )
        )
        await conn.execute(
            "UPDATE assets SET path = coalesce(%s, path), title = coalesce(%s, title), "
            "canonical_url = coalesce(%s, canonical_url), "
            "collection_id = coalesce(%s, collection_id), "
            "current_revision_id = coalesce(%s, current_revision_id), "
            "deleted_at = CASE WHEN %s THEN now() WHEN %s THEN NULL ELSE deleted_at END "
            "WHERE id = %s",
            (
                *fields,
                revision_id,
                kind == "deleted",
                kind == "restored",
                asset.id,
            ),
        )
        source_revision = change.revision.source_revision if change.revision else None
        cursor = await conn.execute(
            "INSERT INTO asset_changes (asset_id, kind, source_revision, old_path, new_path, "
            "change_key) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (
                asset.id,
                kind,
                source_revision or change.source_revision,
                old_path,
                new_path,
                change.change_key,
            ),
        )
        logged = await cursor.fetchone()
        assert logged is not None
        current = await conn.execute(
            "SELECT current_revision_id FROM assets WHERE id = %s", (asset.id,)
        )
        row = await current.fetchone()
        return AppliedChange(True, asset.id, UUID(str(logged[0])), kind, row[0] if row else None)


@dataclass(frozen=True)
class Asset:
    id: UUID
    source_id: UUID
    collection_id: UUID | None
    external_id: str
    path: str
    title: str | None
    canonical_url: str | None
    current_revision_id: UUID | None
    deleted_at: datetime | None
    created_at: datetime


async def get(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str
) -> Asset | None:
    """The asset ``(source_id, external_id)``, deleted or not; callers check ``deleted_at``."""
    cursor = await conn.execute(
        "SELECT id, source_id, collection_id, external_id, path, title, canonical_url, "
        "current_revision_id, deleted_at, created_at FROM assets "
        "WHERE source_id = %s AND external_id = %s",
        (source_id, external_id),
    )
    row = await cursor.fetchone()
    return None if row is None else Asset(*row)


async def current_evidence_id(conn: psycopg.AsyncConnection[Any], asset_id: UUID) -> UUID | None:
    """The id of the evidence in force for the asset; None means no evidence, which is no access."""
    cursor = await conn.execute("SELECT current_evidence_id FROM assets WHERE id = %s", (asset_id,))
    row = await cursor.fetchone()
    if row is None:
        raise UnknownAsset("unknown asset")
    return None if row[0] is None else UUID(str(row[0]))
