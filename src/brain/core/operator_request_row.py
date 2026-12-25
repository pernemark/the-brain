"""How ``brain.core.operator_requests`` changes one row: it is locked, then its guard is looked at.
What the database refuses is told without what is in the row.

Two statements, because the ``WHERE`` of an ``UPDATE`` that waited for the row is looked at again
only when the row has changed: a clock in it would be that of before the wait."""

from __future__ import annotations

import json
from typing import Any, Final

import psycopg

from brain.core.operator_request_bounds import OperatorRequestError
from brain.core.principals import is_name

# What the database says about JSON that it does not take. Its message has the text in it.
NOT_STORED: Final = (
    psycopg.errors.DataError,
    psycopg.errors.IntegrityError,
    psycopg.errors.StatementTooComplex,
)
# The name that the trigger gives to one of its refusals: confirmed after ``expires_at``.
_IN_TIME: Final = "operator_requests_in_time"
_LOCK: Final = (
    "WITH held AS MATERIALIZED (SELECT FROM operator_requests WHERE number = %(number)s FOR UPDATE)"
    " SELECT current_setting('transaction_isolation') FROM (SELECT count(*) FROM held) AS one"
)


def document_of(value: object, most: int) -> str | None:
    """``value`` as JSON, spaced as the table's own text of it; None when it is none, or longer than
    ``most`` bytes."""
    try:
        document = json.dumps(value, allow_nan=False, ensure_ascii=False)
        return document if len(document.encode("utf-8")) <= most else None
    except (TypeError, ValueError, RecursionError):  # a lone surrogate is a ValueError too
        return None


async def change(
    conn: psycopg.AsyncConnection[Any], statement: str, values: dict[str, Any], back: str
) -> tuple[Any, ...] | None:
    """Wait for the row ``number`` and lock it, then ``statement``: what is set, and the whole
    guard. The columns ``back`` of the row, or None: the guard did not hold, nothing changed."""
    if "by" in values and not is_name(values["by"]):  # else the log of the database has the row
        raise OperatorRequestError("whoever decides has the name of a service identity")
    try:
        async with conn.transaction():
            cursor = await conn.execute(_LOCK, values)
            if await cursor.fetchone() != ("read committed",):  # the next one would see less
                raise OperatorRequestError("a request moves in a read committed transaction")
            cursor = await conn.execute(
                f"UPDATE operator_requests SET {statement} RETURNING {back}", values
            )
            return await cursor.fetchone()
    except psycopg.errors.IntegrityConstraintViolation as exc:  # the trigger, whose text is fixed
        if exc.diag.constraint_name != _IN_TIME:
            raise
        return None  # the time ended just after the guard had looked
    except NOT_STORED:
        raise OperatorRequestError("what a request is given cannot be stored") from None


async def moved(conn: psycopg.AsyncConnection[Any], statement: str, values: dict[str, Any]) -> bool:
    """:func:`change`, and whether it did it."""
    return await change(conn, statement, values, "number") is not None
