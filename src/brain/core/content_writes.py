"""What a read of the permissions is recorded for, under the asset's lock
(``docs/work/M12-100.md`` decision 4 and its amendment, points 1, 7 and 8).

Both handlers ask :func:`holds_back` before a write and, after it, hand the read to
:func:`record_confirmed`. What was asked outside the lock only saved questions: what the asset
holds now decides, and a read that was not confirmed for that text gives nobody anything
(``evidence_withdrawal.record_withdrawal``).

* A write that **fetched content** and has no yes for it is made only where it shows nothing new:
  the live asset holds that text as its current ``fetched`` revision, at the same path, under the
  same title and link (an empty title is none). Anything else is held back whole: new content, a
  held text at a new path, another title or link. A collection alone holds nothing back
  (amendment 3, point 13).
* One that **brought no content** is not made either where it would move a held text off its
  path, bring a deleted item back with it, or make a held revision current again.
* Held back, the item keeps what it has: only the collection and the coverage ``stale`` are
  written, and of the read what it takes away.
* Denied content is seen by nobody: ``error`` evidence, whatever the permissions say.

Nothing here decides who may see content.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core import coverage
from brain.core import coverage_policy as policy
from brain.core.catalog import assets, evidence, revisions
from brain.core.catalog.snapshot import AssetState
from brain.core.engine_counts import Counts
from brain.core.item_reads import DENIED, ERROR, FETCHED, KNOWN, Content, Fetch, Read
from brain.core.item_writes import (
    count_held_back,
    record_read,
    record_withdrawal,
    set_collection,
)

Confirmed = tuple[str, str] | None  # the revision and path the read counts for


def _holds_text(state: AssetState | None) -> bool:
    return state is not None and state.revision_status == FETCHED


async def _as_stored(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str, content: Content
) -> bool:
    """Whether title and link are the stored ones, as ``apply_change`` would set them."""
    stored = await assets.get(conn, source_id, external_id)
    return (
        stored is not None
        and (content.title or None) == stored.title
        and content.canonical_url == stored.canonical_url
    )


Shown = tuple[str, str | None, str | None, UUID | None] | None


async def shown(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str, read: Read
) -> Shown:
    """What an item without text shows: path, title, link and current revision. None: not live,
    or ``read`` was true at one moment, so that :func:`renamed_unproven` does not ask."""
    if read.at_one_moment:
        return None
    stored = await assets.get(conn, source_id, external_id)
    if stored is None or stored.deleted_at is not None:
        return None
    return stored.path, stored.title, stored.canonical_url, stored.current_revision_id


async def renamed_unproven(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    after: AssetState,
    was: Shown,
    read: Read,
    counts: Counts,
) -> bool:
    """Where a write changed what an item without text shows (``was`` before it) and the read was
    not true at one moment: nobody keeps it, also whom the evidence of before names, and True."""
    if read.status != KNOWN or read.at_one_moment or _holds_text(after):
        return False
    if await shown(conn, source_id, after.external_id, read) == was:
        return False
    await evidence.record_unreadable(conn, after.id, ERROR, read.now)
    count_held_back(counts)
    return True


async def holds_back(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    external_id: str,
    before: AssetState | None,
    fetch: Fetch | None,
    read: Read,
    named_revision: str | None,
    named_path: str | None,
    confirmed: Confirmed,
) -> bool:
    """Whether the write of this item, which holds ``before``, is not to be made. ``named_revision``
    and ``named_path`` are those of the event or listing, for a write without content."""
    content = None if fetch is None else fetch.content
    if content is not None:
        if read.status != KNOWN:  # the content arrives with evidence that gives nobody anything
            return False
        held = (
            before is not None
            and before.live
            and _holds_text(before)
            and before.revision_source == content.source_revision
            and before.path == content.path
        )
        if confirmed == (content.source_revision, content.path):
            return False
        return not (held and await _as_stored(conn, source_id, external_id, content))
    if before is None:
        return False
    named_current = named_revision in (None, before.revision_source)
    if fetch is not None and fetch.status == DENIED and _holds_text(before) and named_current:
        return True  # a denied text that is held is ``stale`` and nothing else is written
    if _holds_text(before) and (
        not before.live or (named_path is not None and named_path != before.path)
    ):
        return True
    if named_current or named_revision is None:
        return False
    return await revisions.is_fetched(conn, source_id, external_id, named_revision)


async def hold_back(
    conn: psycopg.AsyncConnection[Any],
    state: AssetState | None,
    collection_id: UUID | None,
    read: Read | None,
    now: datetime,
    counts: Counts,
) -> None:
    """Of a write that is not made: the collection, the coverage ``stale`` and what the read takes
    away. A new item and a deleted one get nothing: they are shown to nobody."""
    if state is None or not state.live:
        return
    if state.revision_status == DENIED:  # seen by nobody, its coverage stays (amendment 1)
        if collection_id is not None:
            await set_collection(conn, state.id, collection_id, now)
        if read is not None:
            await evidence.record_unreadable(conn, state.id, ERROR, read.now)
        return
    if collection_id is not None:
        await set_collection(conn, state.id, collection_id, now)
    else:
        await coverage.record(conn, state.id, (policy.Step(policy.NEWER_SEEN),), now)
    if read is None:  # the read is not recorded
        return
    if read.status == KNOWN:
        await _withdraw(conn, state.id, read, counts)
    else:
        await record_read(conn, state.id, read, counts)


async def record_confirmed(
    conn: psycopg.AsyncConnection[Any],
    before: AssetState | None,
    after: AssetState,
    confirmed: Confirmed,
    read: Read,
    counts: Counts,
) -> None:
    """Record the read for what the live asset holds now (``after``): as it is, where it counts for
    that content; else only what it takes away."""
    if read.status != KNOWN:
        await record_read(conn, after.id, read, counts)
    elif after.revision_status == DENIED:
        await evidence.record_unreadable(conn, after.id, ERROR, read.now)
        count_held_back(counts)
    elif confirmed == (after.revision_source, after.path):
        await record_read(conn, after.id, read, counts)
    elif not _holds_text(after):  # title and path: only a read that was true at one moment adds
        if read.at_one_moment:
            await record_read(conn, after.id, read, counts)
        else:
            await _withdraw(conn, after.id, read, counts)
    elif not (
        before is not None
        and before.live
        and _holds_text(before)
        and before.current_revision_id == after.current_revision_id
    ):  # content that is new with this write, without a yes: no write should come here
        await evidence.record_unreadable(conn, after.id, ERROR, read.now)
        count_held_back(counts)
    else:
        await _withdraw(conn, after.id, read, counts)


async def _withdraw(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, read: Read, counts: Counts
) -> None:
    if not await record_withdrawal(conn, asset_id, read, counts):
        count_held_back(counts)
