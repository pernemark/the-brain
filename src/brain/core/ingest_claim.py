"""The claim of a sync's entry that brought no content (``docs/work/M12-118.md``): it shows a
path, a title and a link all the same, so a read of the permissions lets somebody in only if the
source still gives that name after the read.

It is asked only where somebody could gain: the write changes what is shown, or the read names
somebody whom the current ``known`` evidence lacks. Read in the batch transaction, under the
source's checkpoint lock. What is recorded is decided under the asset's lock
(``brain.core.content_writes``); nothing here decides who may see content.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from brain.core import name_calc
from brain.core.catalog import evidence, shown_names
from brain.core.connector_api import Change, ItemRef
from brain.core.content_confirm import Claim
from brain.core.item_reads import DENIED, KNOWN, Fetch, Read


async def textless_claim(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    change: Change,
    fetch: Fetch,
    read: Read,
    *,
    has_call: bool,
) -> Claim | None:
    """None where nothing is read twice and nothing is asked. A claim without a ``name`` cannot be
    asked for: its permissions are read again and its answer is a no. ``has_call``: the connector
    has ``still_gives``."""
    if read.status != KNOWN:
        return None
    assert change.path is not None  # every change that is not a deletion has a path
    ext = change.external_id
    old = (await shown_names.of_items(conn, source_id, [ext])).get(ext)
    after = name_calc.after_write(
        old, change.path, change.title, change.source_revision, fetch.status
    )
    held: tuple[str, ...] = ()
    name, changes = None, True  # a held text or a denied item: read twice, never asked here
    if not after.holds_text and after.status != DENIED:
        changes = old is None or not old.live or after.name != old.name
        new = await evidence.naming_new(conn, source_id, {ext: read.principals})
        if not changes and ext not in new:
            return None
        held = new.get(ext, ())
        name = after.name if after.name.revision is not None else None
        # another title at the stored path and revision breaks the contract of ``still_gives``
        if (
            has_call
            and old is not None
            and change.title
            and old.name.title not in (None, change.title)
            and (after.name.path, after.name.revision) == (old.name.path, old.name.revision)
        ):
            name = None
    if name is None:
        return None if read.at_one_moment else Claim(change.ref, fetch, read, change.ref, None)
    asked = ItemRef(ext, name.path, name.revision)
    return Claim(change.ref, fetch, read, asked, None, held, name=name, changes=changes)
