"""Of one read of an asset's permissions, only what it takes away (``docs/work/M12-95.md``
decision 3).

This module names no table of the evidence: ``brain.core.catalog.evidence`` reads and writes it.
Nothing here logs, and no error message carries a principal.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import evidence
from brain.core.catalog.errors import InvalidInput, UnknownAsset
from brain.core.catalog.evidence_values import (
    RecordedEvidence,
    lacks_a_principal,
    validated_principals,
)


async def record_withdrawal(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    status: str,
    principals: Collection[str],
    read_at: datetime | None,
    now: datetime,
) -> RecordedEvidence | None:
    """Of one read, only what it takes away: for an item whose new content was not stored
    (``docs/work/M12-95.md`` decision 3).

    Compared under the asset row lock; nothing is written (None) unless the current evidence is
    ``known``. A read that names nobody new is recorded as it is, and so is ``unknown`` or
    ``error``. One that names somebody new gives ``error`` evidence if it lacks somebody, else
    nothing: the evidence and its time stay. So nobody is ever added."""
    stored = validated_principals(principals)
    async with conn.transaction():
        cursor = await conn.execute(
            "SELECT 1 FROM assets WHERE id = %s FOR NO KEY UPDATE", (asset_id,)
        )
        if await cursor.fetchone() is None:
            raise UnknownAsset("unknown asset")
        held = await evidence.known_principals(conn, asset_id)
        if held is None:
            return None
        if status != "known":
            return await evidence.record_unreadable(conn, asset_id, status, now)
        if not lacks_a_principal(held, stored):  # nobody new
            if read_at is None:
                raise InvalidInput("a known read needs its time")
            return await evidence.record_known(conn, asset_id, stored, read_at, now)
        if lacks_a_principal(stored, held):
            return await evidence.record_unreadable(conn, asset_id, "error", now)
        return None
