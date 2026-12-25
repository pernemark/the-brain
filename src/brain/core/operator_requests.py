"""Requests of an operator that are carried out later, those over MCP that widen something only
after a person has confirmed them (``docs/work/M13-16.md``; migration ``0029``; ADR 0005).

``waiting`` (for a person) -> ``queued`` -> ``running`` -> ``done`` or ``failed``; ``waiting`` ->
``rejected`` or ``withdrawn``. Each function but :func:`ask` is one guarded statement in the
caller's transaction. It says whether it did it: False or None changed nothing. The trigger of the
table refuses every other move, whoever writes it.

- **Times are the database's.** A guard compares with the moment at which it has the row, not with
  the beginning of the transaction, so a lease that ended while the caller waited for a lock is
  over. ``decided_at`` alone is the beginning of the transaction, as ``sources.updated_at`` is,
  with which it is compared (``docs/work/M13-18.md`` decision 6).
- **Too old** is a ``queued`` row after 24 hours: it is never taken. **Lost** is a ``running`` one
  whose lease is over: nobody takes it again and :func:`extend` says no, so its performer stops; it
  can still say how it ended.
- **Not looked at here:** the settings of the source. Whoever confirms or carries out a step
  compares them with ``settings_digest`` under the row lock of the source. Lock order: the source,
  then the request.
- No error, record or ``repr`` holds a step, a result or a name.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from brain.core.operator_request_bounds import (
    ALREADY_WAITING,
    INVALID,
    TOO_MANY,
    OperatorRequestError,
    Refused,
    look_at_bounds,
)
from brain.core.operator_request_policy import MCP, InvalidSteps, plan
from brain.core.operator_request_reads import (
    COLUMNS,
    EXPIRED,
    LINE,
    LOST,
    NOW,
    QUEUED_FOR,
    QUEUED_UNTIL,
    SHOWN_STATES,
    Request,
    RequestLine,
    confirmed_queued,
    count_waiting,
    get,
    list_requests,
)

__all__ = [
    "ALREADY_WAITING",
    "EXPIRED",
    "INVALID",
    "LOST",
    "QUEUED_FOR",
    "SHOWN_STATES",
    "TOO_MANY",
    "OperatorRequestError",
    "Refused",
    "Request",
    "RequestLine",
    "ask",
    "confirm",
    "confirmed_queued",
    "count_waiting",
    "extend",
    "fail",
    "finish",
    "get",
    "list_requests",
    "reject",
    "start",
    "take",
    "withdraw",
]

MAX_STEPS_BYTES: Final = 256 * 1024
MAX_RESULT_BYTES: Final = 64 * 1024
_FAILED_CODE: Final = re.compile(r"[a-z_]{1,64}")

# The moment at which a guard has the row, after it waited for its lock.
_AT_ONCE: Final = "clock_timestamp()"
_LEASE: Final = f"{_AT_ONCE} + interval '5 minutes'"
_TAKEN: Final = f"state = 'running', started_at = {_AT_ONCE}, lease_until = {_LEASE}"
_TAKEABLE: Final = f"state = 'queued' AND performer = %(performer)s AND {QUEUED_UNTIL} > {_AT_ONCE}"

# What the database says about JSON that it does not take. Its message has the text in it.
_NOT_STORED: Final = (
    psycopg.errors.DataError,
    psycopg.errors.IntegrityError,
    psycopg.errors.StatementTooComplex,
)


def _document(value: object, most: int) -> str | None:
    """``value`` as JSON; None when it is none, or longer than ``most`` bytes. The table measures
    its own text of it, which is never shorter than this one."""
    try:
        document = json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        return document if len(document.encode("utf-8")) <= most else None
    except (TypeError, ValueError, RecursionError):  # a lone surrogate is a ValueError too
        return None


async def ask(
    conn: psycopg.AsyncConnection[Any],
    *,
    channel: str,
    asked_by: str,
    steps: object,
    source_id: UUID | None,
    settings_digest: str | None,
    unconfirmed: bool | None,
) -> RequestLine:
    """Store a request, ``waiting`` when a person confirms it first and ``queued`` when not, or
    raise :class:`Refused` and store nothing.

    The caller holds the row lock of the source, has compared ``settings_digest`` with it and read
    ``unconfirmed`` from it. **The settings of an ``edit`` have passed the console's whole check
    before this is called:** a row is kept for good, so nothing that looks like a credential may
    come here. The digest is None only when there is no source, for ``reindex``, and for a
    ``remove`` whose settings cannot be read.
    """
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise OperatorRequestError("a request is asked for inside a transaction")
    try:
        planned = plan(steps, channel=channel, unconfirmed=unconfirmed)
    except InvalidSteps:
        raise Refused(INVALID) from None
    document = _document(planned.steps, MAX_STEPS_BYTES)
    if document is None or planned.needs_source != (source_id is not None):
        raise Refused(INVALID)
    if channel == MCP:
        await look_at_bounds(conn, planned, source_id)
    values = (channel, asked_by, document, source_id, settings_digest)
    try:
        async with conn.transaction():
            cursor = await conn.execute(
                "INSERT INTO operator_requests (channel, asked_by, steps, source_id, "
                "settings_digest, needs_person, performer, state, asked_at, expires_at) "
                f"VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, %s, {NOW}, "
                f"{NOW} + interval '24 hours') RETURNING {LINE}",
                (
                    *values,
                    planned.needs_person,
                    planned.performer,
                    "waiting" if planned.needs_person else "queued",
                ),
            )
            row = await cursor.fetchone()
    except _NOT_STORED:
        raise Refused(INVALID) from None
    assert row is not None  # an insert returns its row
    return RequestLine(*row)


async def _moved(
    conn: psycopg.AsyncConnection[Any], statement: str, values: dict[str, Any]
) -> bool:
    cursor = await conn.execute(f"UPDATE operator_requests SET {statement}", values)
    return cursor.rowcount == 1


async def confirm(
    conn: psycopg.AsyncConnection[Any], number: int, by: str, shown: str | None
) -> bool:
    """A person confirms what waits. ``shown`` is the digest that the person saw: that of the
    request, or None for a request that has none. False too for the one who asked."""
    return await _moved(
        conn,
        "state = 'queued', decided_by = %(by)s, decided_at = now() "
        f"WHERE number = %(number)s AND state = 'waiting' AND expires_at > {_AT_ONCE} "
        "AND asked_by <> %(by)s AND settings_digest IS NOT DISTINCT FROM %(shown)s::text",
        {"number": number, "by": by, "shown": shown},
    )


async def reject(conn: psycopg.AsyncConnection[Any], number: int, by: str) -> bool:
    """A person says no to what waits."""
    return await _moved(
        conn,
        "state = 'rejected', decided_by = %(by)s, decided_at = now() "
        f"WHERE number = %(number)s AND state = 'waiting' AND expires_at > {_AT_ONCE}",
        {"number": number, "by": by},
    )


async def withdraw(conn: psycopg.AsyncConnection[Any], number: int, by: str) -> bool:
    """The one who asked takes back what waits."""
    return await _moved(
        conn,
        "state = 'withdrawn' WHERE number = %(number)s AND state = 'waiting' "
        f"AND expires_at > {_AT_ONCE} AND asked_by = %(by)s",
        {"number": number, "by": by},
    )


async def take(conn: psycopg.AsyncConnection[Any], performer: str) -> Request | None:
    """The next request of this performer, now ``running`` for five minutes: those that a person
    has confirmed first, then the oldest. None: there is none."""
    cursor = await conn.execute(
        "WITH picked AS MATERIALIZED (SELECT number AS chosen FROM operator_requests "
        f"WHERE {_TAKEABLE} ORDER BY needs_person DESC, number LIMIT 1 FOR UPDATE SKIP LOCKED) "
        f"UPDATE operator_requests SET {_TAKEN} FROM picked WHERE number = chosen "
        f"RETURNING {COLUMNS}",
        {"performer": performer},
    )
    row = await cursor.fetchone()
    return None if row is None else Request(*row)


async def start(conn: psycopg.AsyncConnection[Any], number: int, performer: str) -> Request | None:
    """:func:`take` for this one."""
    cursor = await conn.execute(
        f"UPDATE operator_requests SET {_TAKEN} WHERE number = %(number)s AND {_TAKEABLE} "
        f"RETURNING {COLUMNS}",
        {"number": number, "performer": performer},
    )
    row = await cursor.fetchone()
    return None if row is None else Request(*row)


async def extend(conn: psycopg.AsyncConnection[Any], number: int, performer: str) -> bool:
    """Five more minutes from now. False: the performer has it no longer, and stops."""
    return await _moved(
        conn,
        f"lease_until = {_LEASE} WHERE number = %(number)s AND state = 'running' "
        f"AND performer = %(performer)s AND lease_until > {_AT_ONCE}",
        {"number": number, "performer": performer},
    )


async def _end(
    conn: psycopg.AsyncConnection[Any],
    number: int,
    performer: str,
    code: str | None,
    result: Mapping[str, Any] | None,
) -> bool:
    document = None if result is None else _document(dict(result), MAX_RESULT_BYTES)
    if result is not None and document is None:
        raise OperatorRequestError("the result of a request is a JSON object of at most 64 KiB")
    try:
        async with conn.transaction():
            return await _moved(
                conn,
                "state = %(state)s, failed_code = %(code)s, result = %(result)s::jsonb, "
                f"finished_at = {_AT_ONCE} WHERE number = %(number)s AND state = 'running' "
                "AND performer = %(performer)s",
                {
                    "state": "done" if code is None else "failed",
                    "code": code,
                    "result": document,
                    "number": number,
                    "performer": performer,
                },
            )
    except _NOT_STORED:
        raise OperatorRequestError("the result of a request cannot be stored") from None


async def finish(
    conn: psycopg.AsyncConnection[Any], number: int, performer: str, result: Mapping[str, Any]
) -> bool:
    """It is done, also after its lease was over."""
    return await _end(conn, number, performer, None, result)


async def fail(
    conn: psycopg.AsyncConnection[Any],
    number: int,
    performer: str,
    code: str,
    result: Mapping[str, Any] | None,
) -> bool:
    """It ended with this fixed code, also after its lease was over."""
    if _FAILED_CODE.fullmatch(code) is None:
        raise OperatorRequestError("a failed code is lower-case letters and _")
    return await _end(conn, number, performer, code, result)
