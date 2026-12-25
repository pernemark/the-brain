"""The name of a source by its id, and whether a name exists (``docs/work/M13-20.md`` decision 1),
for operator code. A removed source has its name too.

Neither reads the settings, so a source whose settings Python cannot represent, or a very large
one, is found like any other. Whatever the caller may see, so only the operator's path imports this
module (``brain.operations`` and ``brain.testing``; architecture rule ``source-overview``).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

__all__ = ["exists", "name_of"]


async def name_of(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> str | None:
    """The source's name; None when no source has the id."""
    cursor = await conn.execute("SELECT name FROM sources WHERE id = %s", (source_id,))
    row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def exists(conn: psycopg.AsyncConnection[Any], name: str) -> bool:
    """Whether a source has exactly this name."""
    cursor = await conn.execute("SELECT 1 FROM sources WHERE name = %s", (name,))
    return await cursor.fetchone() is not None
