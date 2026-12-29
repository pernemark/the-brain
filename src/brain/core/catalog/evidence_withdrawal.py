"""Of one read of an asset's permissions, only what it takes away (``docs/work/M12-95.md``
decision 3).

This module names no table of the evidence: ``brain.core.catalog.evidence`` reads and writes it.
Nothing here logs, and no error message carries a principal.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import evidence
from brain.core.catalog.errors import InvalidInput, UnknownAsset
from brain.core.catalog.evidence_values import (
    RecordedEvidence,
    validated_principals,
)
from brain.core.principals import PUBLIC, in_both


async def record_withdrawal(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    status: str,
    principals: Collection[str],
    read_at: datetime | None,
    now: datetime,
) -> RecordedEvidence | None:
    """Of one read, only what it takes away: for content the read was not confirmed for, new
    content that was not stored, and an item a retired collection holds (``docs/work/M12-95.md``
    decision 3, ``docs/work/M12-100.md`` decision 4 a).

    Compared under the asset row lock; nothing is written (None) unless the current evidence is
    ``known``. ``unknown`` or ``error``, and a read that names nobody new, are recorded as they
    are. Of a read that names somebody new, those whom the current evidence names too are recorded,
    with the time of the read, and the answer is ``narrowed``; if there is nobody, ``error`` where
    somebody lost the item, else nothing. So nobody is ever added."""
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
        if PUBLIC in held or set(stored) <= set(held):  # nobody new
            if read_at is None:
                raise InvalidInput("a known read needs its time")
            return await evidence.record_known(conn, asset_id, stored, read_at, now)
        both = in_both(held, stored)
        if both:
            if read_at is None:
                raise InvalidInput("a known read needs its time")
            recorded = await evidence.record_known(conn, asset_id, sorted(both), read_at, now)
            return replace(recorded, narrowed=True)
        if held:
            recorded = await evidence.record_unreadable(conn, asset_id, "error", now)
            return replace(recorded, narrowed=True)
        return None
