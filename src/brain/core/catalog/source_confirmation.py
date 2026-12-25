"""The mark on a source whose settings no person has confirmed goes away here, and nowhere else
(``docs/work/M13-28.md`` decision 1, spec D5 and the amendment of 2026-12-24).

``sources.unconfirmed`` is true for a source that a client added over MCP. A person's act takes the
mark away for good: the database refuses to set it again (migration 0029). No database right
protects the column, so an architecture rule does (``source-confirmed``): only ``brain.operations``
reaches this module, and no other text writes the column.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from brain.core.catalog.errors import CatalogError


async def confirm(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Take the mark away; True when there was one. Nothing else changes, ``updated_at`` neither.

    Only for a person's act, on settings that this person was shown. The caller holds the row lock
    (``sources.lock_live``) and has compared the digest that the person sent with the locked row, in
    this same transaction. Outside a transaction no lock is held: that is an error.
    """
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CatalogError("a source is confirmed only inside a transaction")
    cursor = await conn.execute(
        "UPDATE sources SET unconfirmed = false WHERE id = %s AND unconfirmed", (source_id,)
    )
    return cursor.rowcount == 1
