"""The permission terms of assets for the search indexer (``docs/work/M08-2.md`` D-c to D-g).

The indexer (M08-3) never reads evidence itself: it asks :func:`terms_for_assets` and stores
``IndexTerms.fields()`` exactly on each document. An id left out of the result (deleted, a
tombstone, or never existed) has its document removed. The terms come from the facts the rule
reads (``evaluator.facts_for``) through the pure ``index_terms_policy.terms_for``.

Errors propagate. A failing read fails the indexing job, which is retried; it never becomes empty
terms written over good ones. Reads go through the connection given only: nothing here commits,
rolls back or opens a connection.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.permissions import evaluator
from brain.permissions.index_terms_policy import IndexTerms, terms_for
from brain.permissions.permission_policy import Freshness

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

MAX_ASSETS: Final = 1000
_IDS_TEXT = "asset_ids must be a list, tuple or set of at most 1000 UUIDs"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _checked(asset_ids: object) -> frozenset[UUID]:
    if not isinstance(asset_ids, list | tuple | set | frozenset) or type(asset_ids) not in (
        list,
        tuple,
        set,
        frozenset,
    ):
        raise ValueError(_IDS_TEXT)
    if len(asset_ids) > MAX_ASSETS or any(type(value) is not UUID for value in asset_ids):
        raise ValueError(_IDS_TEXT)
    return frozenset(asset_ids)


async def terms_for_assets(
    conn: Conn,
    asset_ids: Collection[UUID],
    *,
    freshness: Freshness,
    clock: Clock = _utc_now,
) -> dict[UUID, IndexTerms]:
    """The index terms of each live asset among ``asset_ids``. ``ValueError`` (fixed text) for
    more than :data:`MAX_ASSETS` ids or an id that is not exactly a ``UUID``, before any read."""
    wanted = _checked(asset_ids)
    if not wanted:
        return {}
    found = await evaluator.facts_for(conn, wanted)
    now = clock()
    terms: dict[UUID, IndexTerms] = {}
    for facts in found:
        if facts.asset_id not in wanted:
            continue
        made = terms_for(facts, freshness, now)
        if made is not None:
            terms[facts.asset_id] = made
    return terms
