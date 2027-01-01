"""Assets and the change log: ``apply_change`` records what a source reports, once (spec D8, D13).

An asset is ``(source_id, external_id)``. Each observed event carries a ``change_key`` that
identifies it; applying the same key again changes nothing. Everything one change does (the asset,
its revision, the deletion mark, the log row) happens in one transaction, with the asset row locked,
so concurrent applications for one asset are serialised.

Effective kinds, by what the catalog already holds:

* unknown asset, any kind but ``deleted``: ``added`` (the asset is created; ``path`` is required);
* unknown asset, ``deleted``: a tombstone is created, already deleted (``path`` is the reported
  path or else the external id), and ``deleted`` is logged, so the deletion is recorded and its key
  is consumed even when the source reports it before the asset (D13);
* live asset and a ``path`` that differs: ``renamed`` (id and revisions are kept), whatever kind
  the source reported; otherwise ``changed``;
* live asset, ``deleted``: ``deleted`` (``deleted_at`` set in the same transaction);
* deleted asset, ``added``: ``restored`` (``deleted_at`` is cleared). Only ``added`` restores;
* deleted asset, any other kind (a stale ``changed`` or ``renamed``, a second ``deleted``):
  ``ignored``. The asset is not touched and nothing is revived (D13); the key is logged as
  ``ignored`` so that replaying it later stays a no-op.

Idempotency (D8): every change that reaches an asset row, applied or ignored, leaves one
``asset_changes`` row holding its ``change_key``, and a key already logged for the asset is a
no-op forever, whatever happened to the asset since. A key is scoped to its asset. Nothing is
stored for a change that raises, so the connector may retry it.

This module decides nothing about who may see content; the deletion mark is data for
``brain.permissions`` (ADR 0003, D5).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core import text_policy
from brain.core.catalog import asset_row, revisions, text_checks
from brain.core.catalog.errors import CatalogError, InvalidInput, UnknownAsset
from brain.core.catalog.revisions import RevisionInput

REPORTED_KINDS = ("added", "changed", "renamed", "deleted")


@dataclass(frozen=True)
class Change:
    """One event a source reported. ``change_key`` identifies the event (a commit, an event id).

    ``title``: ``None`` keeps the stored one, an empty text removes it (the column is ``NULL``)."""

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
        text_checks.check(
            (self.external_id, text_policy.MAX_KEY_BYTES, False),
            (self.change_key, text_policy.MAX_STORED_KEY_BYTES, False),
            (self.path, text_policy.MAX_PATH_BYTES, True),
            (self.title, text_policy.MAX_TITLE_BYTES, True),
            (self.canonical_url, text_policy.MAX_URL_BYTES, True),
            (self.source_revision, text_policy.MAX_KEY_BYTES, True),
        )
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
    """``applied`` is False for a replayed key and for an ``ignored`` change (kind ``ignored``)."""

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


async def _lock(conn: psycopg.AsyncConnection[Any], change: Change) -> _Locked:
    """Create the asset (or its tombstone) when first reported, and lock its row."""
    created = False
    if change.kind == "deleted":
        cursor = await conn.execute(
            "INSERT INTO assets (source_id, collection_id, external_id, path, deleted_at) "
            "VALUES (%s, %s, %s, %s, now()) ON CONFLICT (source_id, external_id) DO NOTHING "
            "RETURNING id",
            (
                change.source_id,
                change.collection_id,
                change.external_id,
                change.path or change.external_id,
            ),
        )
        created = await cursor.fetchone() is not None
    elif change.path is None:
        # Only a new asset needs a path.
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
        "WHERE source_id = %s AND external_id = %s FOR NO KEY UPDATE",
        (change.source_id, change.external_id),
    )
    row = await cursor.fetchone()
    assert row is not None  # inserted above, or already there
    return _Locked(UUID(str(row[0])), row[1], row[2], created)


def _effective_kind(change: Change, asset: _Locked) -> tuple[str, str | None, str | None]:
    """The kind to log with its old and new path."""
    renamed = change.path is not None and change.path != asset.path
    if asset.created:
        if change.kind == "deleted":
            return "deleted", None, None
        return "added", None, change.path
    if asset.deleted:
        if change.kind == "added":
            return "restored", asset.path, change.path or asset.path
        return "ignored", None, None
    if change.kind == "deleted":
        return "deleted", asset.path, None
    if renamed:
        return "renamed", asset.path, change.path
    return "changed", None, None


async def _log(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    kind: str,
    source_revision: str | None,
    old_path: str | None,
    new_path: str | None,
    change: Change,
) -> UUID:
    cursor = await conn.execute(
        "INSERT INTO asset_changes (asset_id, kind, source_revision, old_path, new_path, "
        "change_key) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (
            asset_id,
            kind,
            source_revision or change.source_revision,
            old_path,
            new_path,
            change.change_key,
        ),
    )
    row = await cursor.fetchone()
    assert row is not None
    return UUID(str(row[0]))


async def apply_change(conn: psycopg.AsyncConnection[Any], change: Change) -> AppliedChange:
    """Apply one reported change, once per ``(asset, change_key)``, in one transaction.

    A constraint violation of the database is a :class:`CatalogError` with fixed text, never the
    driver's, which echoes the failing row.
    """
    try:
        return await _apply(conn, change)
    except psycopg.errors.IntegrityError:
        raise CatalogError("the database rejected the change") from None


async def _apply(conn: psycopg.AsyncConnection[Any], change: Change) -> AppliedChange:
    async with conn.transaction():
        asset = await _lock(conn, change)
        cursor = await conn.execute(
            "SELECT c.id, c.kind, a.current_revision_id FROM asset_changes c "
            "JOIN assets a ON a.id = c.asset_id WHERE c.asset_id = %s AND c.change_key = %s",
            (asset.id, change.change_key),
        )
        seen = await cursor.fetchone()
        if seen is not None:
            return AppliedChange(False, asset.id, UUID(str(seen[0])), seen[1], seen[2])
        kind, old_path, new_path = _effective_kind(change, asset)
        source_revision = change.revision.source_revision if change.revision else None
        revision_id = None
        if kind == "ignored":
            logged_id = await _log(conn, asset.id, kind, source_revision, None, None, change)
            return AppliedChange(False, asset.id, logged_id, kind, None)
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
        await asset_row.drop_old_name(conn, asset.id, fields, revision_id)
        await conn.execute(
            "UPDATE assets SET path = coalesce(%s, path), "
            "title = nullif(coalesce(%s, title), ''), canonical_url = coalesce(%s, canonical_url), "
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
        logged_id = await _log(conn, asset.id, kind, source_revision, old_path, new_path, change)
        current = await conn.execute(
            "SELECT current_revision_id FROM assets WHERE id = %s", (asset.id,)
        )
        row = await current.fetchone()
        return AppliedChange(True, asset.id, logged_id, kind, row[0] if row else None)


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
