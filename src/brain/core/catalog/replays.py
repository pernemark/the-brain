"""Whether an asset already is what a change with a replayed key would have made it.

``assets.apply_change`` changes nothing for a key it has logged. A retried reconcile keeps its
keys, so an item written by an earlier attempt and changed at the source since stays as that attempt
wrote it (``docs/work/M12-20.md`` decision 5). ``holds`` compares the five values a change sets,
each as ``apply_change`` would set it: a path, title, link or collection the change leaves unset
keeps the stored value and is no difference. An empty title says that there is none: a difference
from a stored text, and none from ``NULL`` or an empty text (``docs/work/M12-23.md``). The revision
is the exception, and fails closed: a change that carries none never holds, and the current revision
must have the same source revision **and** the same content hash.

A read. The caller holds the asset's row lock (``apply_change`` took it in the same transaction).
This module decides nothing about who may see content.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog.assets import Change

_CURRENT = (
    "SELECT a.path, coalesce(a.title, ''), a.canonical_url, a.collection_id, "
    "r.source_revision, r.content_hash "
    "FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "WHERE a.source_id = %s AND a.external_id = %s"
)


async def holds(conn: psycopg.AsyncConnection[Any], change: Change) -> bool:
    revision = change.revision
    if revision is None:
        return False
    cursor = await conn.execute(_CURRENT, (change.source_id, change.external_id))
    row = await cursor.fetchone()
    if row is None:  # no asset, or none of its revisions is current
        return False
    written = (change.path, change.title, change.canonical_url, change.collection_id)
    return all(new is None or new == old for new, old in zip(written, row[:4], strict=True)) and (
        row[4:] == (revision.source_revision, revision.content_hash)
    )
