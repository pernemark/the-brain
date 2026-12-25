"""How many requests over MCP there may be (``docs/work/M13-16.md`` decision 6), looked at by
``operator_requests.ask``, under one lock and before it stores anything.

- With a person: at most 20 that wait, and one for each source. Without: one that is not finished
  for each action and source, or for each action when it has no source.
- At most 30 in an hour, whatever became of them.

A row whose time is over keeps its state in the table and does not count, so no unique index could
do this. Requests of the channel ``console`` neither count nor are bounded.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.operator_request_policy import MCP, Plan
from brain.core.operator_request_reads import NOW, QUEUED_UNTIL

TOO_MANY: Final = "too_many_requests"
ALREADY_WAITING: Final = "already_waiting"
INVALID: Final = "invalid"

MAX_WAITING: Final = 20
MAX_PER_HOUR: Final = 30
# Held to the end of the transaction by every request over MCP ("brainask" as 64 bits).
ASK_LOCK: Final = int.from_bytes(b"brainask", "big")

_BOUNDS: Final = f"""
SELECT
    min(number) FILTER (WHERE CASE WHEN %(person)s
        THEN state = 'waiting' AND expires_at > {NOW} AND source_id = %(source)s
        ELSE NOT needs_person AND steps -> 0 ->> 'action' = %(action)s
            AND source_id IS NOT DISTINCT FROM %(source)s
            AND ((state = 'queued' AND {QUEUED_UNTIL} > {NOW})
                OR (state = 'running' AND lease_until > {NOW})) END),
    count(*) FILTER (WHERE state = 'waiting' AND expires_at > {NOW}),
    (SELECT ceil(extract(epoch FROM asked_at + interval '1 hour' - {NOW}))::int
        FROM operator_requests
        WHERE channel = '{MCP}' AND asked_at > {NOW} - interval '1 hour'
        ORDER BY asked_at DESC, number DESC OFFSET {MAX_PER_HOUR - 1} LIMIT 1)
FROM operator_requests
WHERE channel = '{MCP}' AND state IN ('waiting', 'queued', 'running')
"""


class OperatorRequestError(Exception):
    """A call that is a mistake of the caller. Messages are fixed text."""


class Refused(Exception):
    """:func:`ask` stored nothing. ``code``: ``invalid``, ``already_waiting`` (``number``: the one
    that waits or runs) or ``too_many_requests`` (``retry_after`` in seconds, or None when too many
    wait for a person)."""

    def __init__(
        self, code: str, *, number: int | None = None, retry_after: int | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.number = number
        self.retry_after = retry_after


async def look_at_bounds(
    conn: psycopg.AsyncConnection[Any], planned: Plan, source_id: UUID | None
) -> None:
    """:class:`Refused` when a bound of the channel ``mcp`` is reached. One caller at a time, from
    here to the end of its transaction."""
    cursor = await conn.execute(
        "SELECT pg_advisory_xact_lock(%s), current_setting('transaction_isolation')", (ASK_LOCK,)
    )
    row = await cursor.fetchone()
    if row is None or row[1] != "read committed":  # an older snapshot misses what the last one did
        raise OperatorRequestError("a request is asked for in a read committed transaction")
    cursor = await conn.execute(
        _BOUNDS,
        {
            "person": planned.needs_person,
            "source": source_id,
            "action": planned.steps[0]["action"],
        },
    )
    row = await cursor.fetchone()
    assert row is not None  # an aggregate has a row
    same, waiting, retry_after = row
    if same is not None:
        raise Refused(ALREADY_WAITING, number=same)
    if planned.needs_person and waiting >= MAX_WAITING:
        raise Refused(TOO_MANY)
    if retry_after is not None:
        raise Refused(TOO_MANY, retry_after=retry_after)
