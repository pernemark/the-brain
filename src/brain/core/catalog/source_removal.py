"""Removing a source for good (``docs/work/M13-4.md``, spec D13).

:func:`remove` is the only writer of ``sources.removed_at``, and nothing clears it. The schema makes
a removed source a disabled one, so its content is invisible at the first permission decision after
the commit, and no reader has to know about removal. Its name stays taken: ``sources.upsert``,
``sources.lock_live`` and ``secret_bindings.bind`` refuse it.

The configuration, assets, runs and checkpoint stay until the retention purge. Queued jobs end
without work; a running job may finish its writes, which stay invisible, and keeps the credential
it started with. The caller deletes the entered credential files after the commit, and may repeat
the call to do so.

Only the operator's path calls this (``brain.operations``, and ``brain.testing``; an architecture
rule enforces it).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.secret_bindings import unbind
from brain.core.catalog.sources import LATER

__all__ = ["remove"]

# FOR NO KEY UPDATE: waits for `bind`, `upsert`, `lock_live` and another removal, and not for a
# sync, whose inserts of this source's rows hold only the foreign keys' FOR KEY SHARE.
_LOCK = "SELECT removed_at IS NOT NULL FROM sources WHERE id = %s FOR NO KEY UPDATE"
_REMOVE = (
    f"UPDATE sources SET enabled = false, removed_at = now(), updated_at = {LATER} WHERE id = %s"
)


async def remove(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Disable the source, mark it removed and drop its secret binding, in one transaction.

    False, changing nothing, when it is already removed. :class:`InvalidInput` for an unknown id.
    """
    async with conn.transaction():
        cursor = await conn.execute(_LOCK, (source_id,))
        row = await cursor.fetchone()
        if row is None:
            raise InvalidInput("the source does not exist")
        if row[0]:
            return False
        await conn.execute(_REMOVE, (source_id,))
        await unbind(conn, source_id)
    return True
