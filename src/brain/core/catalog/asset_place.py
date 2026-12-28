"""The collection of an asset, written alone (``docs/work/M12-96.md``, amendment 2).

For an item whose new content was not stored: it keeps its revision and its path, but the
collection that the source names for it is the one that counts, because an operator who retires that
collection expects the item to go with it. There is no change row, so nothing says that the change
was applied, and a retry still applies it. Every other write of a collection is a change of the item
(``assets.apply_change``).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg


async def set_collection(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, collection_id: UUID
) -> None:
    """The caller holds the asset row, knows that the asset is live, and has locked both
    collections (``retired_reads.hold_of``)."""
    await conn.execute(
        "UPDATE assets SET collection_id = %s WHERE id = %s", (collection_id, asset_id)
    )
