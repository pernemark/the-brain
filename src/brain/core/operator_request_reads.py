"""The rows of ``operator_requests`` as they are shown (``docs/work/M13-16.md`` decision 8). Its
users take all of this from ``brain.core.operator_requests``, which alone writes the table.

A state is *shown* as ``expired`` when the time of a ``waiting`` or ``queued`` row is over, and as
``lost`` when the lease of a ``running`` one is; the table keeps the stored one. A statement works
the shown states out for itself, by the time of the database at which it began, so a page is
filtered, cut and answered by one time.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

EXPIRED: Final = "expired"
LOST: Final = "lost"
SHOWN_STATES: Final = (
    *("waiting", "queued", "running", "done", "failed", "rejected", "withdrawn"),
    *(EXPIRED, LOST),
)
QUEUED_FOR: Final = timedelta(hours=24)
MAX_LIMIT: Final = 100

# When a queued row is too old: 24 hours after it was confirmed, or asked for when that needed
# nobody.
QUEUED_UNTIL: Final = "(coalesce(decided_at, asked_at) + interval '24 hours')"
NOW: Final = "statement_timestamp()"
_SHOWN: Final = (
    f"CASE WHEN state = 'waiting' AND expires_at <= {NOW} THEN '{EXPIRED}' "
    f"WHEN state = 'queued' AND {QUEUED_UNTIL} <= {NOW} THEN '{EXPIRED}' "
    f"WHEN state = 'running' AND lease_until <= {NOW} THEN '{LOST}' ELSE state END"
)
LINE: Final = (
    f"number, {_SHOWN}, channel, asked_by, asked_at, expires_at, source_id, settings_digest, "
    "needs_person, performer, decided_by, decided_at, started_at, lease_until, finished_at, "
    "failed_code, ARRAY(SELECT step ->> 'action' FROM jsonb_array_elements(steps) "
    "WITH ORDINALITY AS each (step, place) ORDER BY place)"
)
COLUMNS: Final = f"{LINE}, steps, result"


@dataclass(frozen=True, repr=False)
class RequestLine:
    """A request without what its steps say and without its result."""

    number: int
    state: str  # the shown one
    channel: str
    asked_by: str
    asked_at: datetime
    expires_at: datetime  # of the waiting
    source_id: UUID | None
    settings_digest: str | None
    needs_person: bool
    performer: str
    decided_by: str | None
    decided_at: datetime | None
    started_at: datetime | None
    lease_until: datetime | None
    finished_at: datetime | None
    failed_code: str | None
    actions: list[str]

    @property
    def queued_until(self) -> datetime:
        """Until when it is carried out, once it is queued."""
        return (self.decided_at or self.asked_at) + QUEUED_FOR

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.number} {self.state}>"


@dataclass(frozen=True, repr=False)
class Request(RequestLine):
    """A request with all that it holds. ``repr`` shows its number and its state."""

    steps: list[dict[str, Any]]
    result: dict[str, Any] | None


async def get(conn: psycopg.AsyncConnection[Any], number: int) -> Request | None:
    cursor = await conn.execute(
        f"SELECT {COLUMNS} FROM operator_requests WHERE number = %s", (number,)
    )
    row = await cursor.fetchone()
    return None if row is None else Request(*row)


async def last_done(
    conn: psycopg.AsyncConnection[Any],
    action: str,
    before: datetime,
    holding: Mapping[str, Any] | None = None,
) -> Request | None:
    """The last request with this one action that was done before a time; None when there is none.
    One that failed does not count. ``holding``: arguments that its step must also hold."""
    cursor = await conn.execute(
        f"SELECT {COLUMNS} FROM operator_requests WHERE state = 'done' AND finished_at < %s "
        "AND jsonb_array_length(steps) = 1 AND steps -> 0 @> %s "
        "ORDER BY finished_at DESC, number DESC LIMIT 1",
        (before, Jsonb({**(holding or {}), "action": action})),
    )
    row = await cursor.fetchone()
    return None if row is None else Request(*row)


async def list_requests(
    conn: psycopg.AsyncConnection[Any],
    states: Collection[str] | None,
    before: int | None,
    limit: int,
) -> list[RequestLine]:
    """The newest ``limit`` requests (1 to 100) with a number below ``before``, of those whose
    *shown* state is one of ``states``; None: of all. The next page begins before the last number
    of this one."""
    wanted = None if states is None else sorted(states)
    if wanted is not None and not set(wanted) <= set(SHOWN_STATES):
        raise ValueError("a state is not one that is shown")
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("limit must be 1 to 100")
    cursor = await conn.execute(
        f"SELECT {LINE} FROM operator_requests "
        "WHERE (%(before)s::bigint IS NULL OR number < %(before)s) "
        f"AND (%(states)s::text[] IS NULL OR {_SHOWN} = ANY (%(states)s::text[])) "
        "ORDER BY number DESC LIMIT %(limit)s",
        {"before": before, "states": wanted, "limit": limit},
    )
    return [RequestLine(*row) for row in await cursor.fetchall()]


async def count_waiting(conn: psycopg.AsyncConnection[Any]) -> int:
    """How many wait for a person now."""
    cursor = await conn.execute(
        f"SELECT count(*) FROM operator_requests WHERE state = 'waiting' AND expires_at > {NOW}"
    )
    row = await cursor.fetchone()
    assert row is not None  # a count has a row
    return int(row[0])


async def confirmed_queued(conn: psycopg.AsyncConnection[Any], performer: str) -> bool:
    """Whether a request that a person has confirmed waits for this performer."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT FROM operator_requests WHERE state = 'queued' AND needs_person "
        f"AND performer = %s AND {QUEUED_UNTIL} > {NOW})",
        (performer,),
    )
    row = await cursor.fetchone()
    assert row is not None  # EXISTS has a row
    return bool(row[0])
