"""The link of an item as a reconcile listed it, written alone (``docs/work/M12-106.md``
decision 2).

The content and its link are written together (``assets.apply_change``, ``revisions.record``). An
item that is listed at the path and revision stored here is not fetched, so where the link says more
than the revision, such as a commit, it would stay that of the last ``fetch``. This write leaves no
change row (``snapshot.changed`` does not look at it) and changes nothing but the two links.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

# One statement. The asset's link and the revision's (with its history, which is written and
# compared together with it) are each written only where they differ.
_WRITE = (
    "WITH of_asset AS (UPDATE assets SET canonical_url = %(link)s "
    "WHERE id = %(asset)s AND canonical_url IS DISTINCT FROM %(link)s) "
    "UPDATE asset_revisions SET canonical_url = %(link)s, link_history = %(history)s "
    "WHERE id = %(revision)s AND asset_id = %(asset)s AND crawl_status <> 'removed' "
    "AND (canonical_url, link_history) IS DISTINCT FROM (%(link)s, %(history)s::text)"
)


async def write_listed(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    revision_id: UUID,
    *,
    link: str,
    history: str | None,
) -> None:
    """The caller holds the asset row locked and has seen, under that lock, that the item is what
    was listed and that ``revision_id`` is its current revision."""
    params = {"asset": asset_id, "revision": revision_id, "link": link, "history": history}
    await conn.execute(_WRITE, params)
