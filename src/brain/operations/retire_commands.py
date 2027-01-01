"""The four subcommands of ``python -m brain.operations.retire``, over a connection (M12-5).

The collection state is read and written only through ``brain.permissions.collection_states``;
this module decides no access and holds no query of its own. The connection must be in
autocommit mode: a write runs in one transaction, and its result exists only once the commit
returned. Audit records carry ids only, never a name or an external id.

``retire`` and ``reinstate`` are also steps of requests (``command_step``): each then runs in a
savepoint of the step's transaction.

**Retiring wins** (``docs/work/M13-25.md`` decision 7): ``retire`` also ends the requests that
would reinstate the collection, before it locks its row, and waits for them for a short time only.
When it could not, it retires all the same and says :class:`NotEnded`: a request that goes on can
reinstate the collection.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import psycopg

from brain.core import operator_request_stop as request_stop
from brain.core.catalog import source_names
from brain.core.operator_request_stop import MOST_SECONDS
from brain.operations.command_step import Record, Step, end_requests, keep, limit_to_rest
from brain.operations.retire_calc import Row, iso_utc
from brain.permissions import collection_states
from brain.permissions.collection_states import MAX_LIMIT, CollectionState

Conn = psycopg.AsyncConnection[Any]

logger = logging.getLogger("brain.operations.retire")

UNKNOWN_SOURCE = "unknown_source"
UNKNOWN_COLLECTION = "unknown_collection"
REINSTATE_NOTE = (
    "items are visible again only where their permission evidence is fresh; "
    "search finds those that an index job took out meanwhile only after the next sync, reconcile "
    "or reindex of the source; "
    "items that the source changed meanwhile, or all of them after a long retirement, stay hidden "
    "until their next change or a reconcile of the source, which only its reconcile_schedule "
    "starts: a source without one needs one; items that were purged "
    "return only when the source is read again (nothing is purged within the retention window)"
)


class Refused(Exception):
    """The command names something that does not exist. ``code`` is one of the fixed codes."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NotEnded(Exception):
    """The collection is not known to be retired, for the error of this class."""

    def __init__(self, error: str) -> None:
        super().__init__("requests not ended")
        self.error = error


_BOUND = f"SET LOCAL statement_timeout = {int(MOST_SECONDS * 1000)}"


@dataclass(frozen=True)
class Page:
    rows: list[Row]
    next_id: str | None


def _state_fields(state: CollectionState) -> dict[str, str | None]:
    since = iso_utc(state.retired_at)
    return {"state": "live" if since is None else "retired", "retired_since": since}


async def _known_source(conn: Conn, source_name: str) -> None:
    # A source with no collection is known too, which the collection reads cannot tell.
    if not await source_names.exists(conn, source_name):
        raise Refused(UNKNOWN_SOURCE)


async def _find(conn: Conn, source_name: str, external_id: str) -> CollectionState:
    found = await collection_states.find(conn, source_name, external_id)
    if found is None:
        await _known_source(conn, source_name)
        raise Refused(UNKNOWN_COLLECTION)
    return found


async def list_collections(conn: Conn, source_name: str, after: str | None, limit: int) -> Page:
    await _known_source(conn, source_name)
    states = await collection_states.list_for_source(
        conn, source_name, after=after, limit=min(limit + 1, MAX_LIMIT)
    )
    more = len(states) > limit
    if limit == MAX_LIMIT and len(states) == MAX_LIMIT:  # no room to ask for one more at once
        last = states[-1].external_id
        more = bool(await collection_states.list_for_source(conn, source_name, after=last, limit=1))
    states = states[:limit]
    rows: list[Row] = [
        {"external_id": s.external_id, "name": s.name, **_state_fields(s)} for s in states
    ]
    return Page(rows, states[-1].external_id if more else None)


async def show(conn: Conn, source_name: str, external_id: str) -> Row:
    found = await _find(conn, source_name, external_id)
    return {
        "id": str(found.id),
        "source_id": str(found.source_id),
        "external_id": found.external_id,
        "name": found.name,
        **_state_fields(found),
    }


def _audit(
    message: str, found: CollectionState, step: Step | None, level: int = logging.INFO
) -> None:
    fields = {"source_id": str(found.source_id), "collection_id": str(found.id)}
    keep(Record(logger, message, fields, level), step)


async def retire(conn: Conn, source_name: str, external_id: str, step: Step | None = None) -> Row:
    found = None
    try:
        async with conn.transaction():
            if step is None:
                await conn.execute(_BOUND.encode())
            found = await _find(conn, source_name, external_id)
            which = request_stop.of_collection(found.source_id, external_id)
            began = asyncio.get_running_loop().time()
            ended = await end_requests(conn, which, step)
            await limit_to_rest(conn, began, asyncio.get_running_loop().time())
            stored = await collection_states.retire(conn, found.id)  # locks the row first
            if stored is None:
                raise Refused(UNKNOWN_COLLECTION)
    except psycopg.errors.QueryCanceled as error:
        if found is None:
            raise
        _audit("collection not known to be retired", found, step, logging.WARNING)
        raise NotEnded(type(error).__name__) from None
    if step is None:
        ended.record()
    else:
        step.ended.append(ended)
    if ended.error is not None:
        _audit("collection not known to be retired", found, step, logging.WARNING)
        raise NotEnded(ended.error)
    changed = found.retired_at != stored
    if changed:
        _audit("collection retired", found, step)
    return {"state": "retired", "retired_since": iso_utc(stored), "changed": changed}


async def reinstate(
    conn: Conn, source_name: str, external_id: str, step: Step | None = None
) -> Row:
    async with conn.transaction():
        if step is not None:
            await step.extend()
        found = await _find(conn, source_name, external_id)
        changed = await collection_states.reinstate(conn, found.id)
        if changed is None:
            raise Refused(UNKNOWN_COLLECTION)
    if changed:
        _audit("collection reinstated", found, step)
    return {"state": "live", "changed": changed, "note": REINSTATE_NOTE}
