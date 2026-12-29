"""How requests of an operator are ended from outside, because somebody switched off what they would
switch on, or the one in whose name they are done (``docs/work/M13-38.md`` decisions 1 and 5).

A request is ended by ending its lease, for every performer. One that was ``queued`` is ``lost``
then; the performer of one that is ``running`` gets a no from its next ``extend`` and stops. What it
did before stays done. One that waits for a person, one that is over, ``expired`` or ``lost`` stays
as it is.

**Also what would switch on again** what is switched off (``docs/work/M13-25.md`` decision 7):
the ``reinstate`` of a collection that is retired, the ``operator_add`` and ``operator_enable`` of
an identity that is disabled, the ``identity_enable`` and ``identity_set_*`` of a reading identity
(``docs/work/M12-85.md``).

**Locking and ending are two calls** in the caller's READ COMMITTED transaction, so that a step of a
request can extend its own lease between them: it gives the number of its own request to
:func:`hold`, and ends the others only after a yes.

- :func:`hold` locks every ``queued`` and ``running`` row that fits, whatever its times say: a row
  whose lease another transaction has just extended, and not committed yet, looks like a lost one.
- :func:`end` reads the clock once they are locked, and ends those that could still act.

Lock order, everywhere: the source, then the requests by their numbers, then the identity.

**Whoever switches something off does not wait for the requests for long.** Both calls have one
limit together, ``statement_timeout``: a ``lock_timeout`` counts anew for each row. :func:`end` can
wait too, although it has its rows: for a lock on the whole table (``CREATE INDEX``, a migration).
It gets what :func:`hold` left over. What was switched off is committed also when its requests could
not be ended (:func:`end_or_go_on`).

No record or error holds a name, a number or a step.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass, replace
from typing import Any, Final
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from brain.core.operator_request_bounds import OperatorRequestError
from brain.core.operator_request_reads import QUEUED_UNTIL
from brain.core.principals import is_name

logger = logging.getLogger(__name__)

ENABLE: Final = "enable"
APPROVE: Final = "approve"
IDENTITY: Final = "identity"
REINSTATE: Final = "reinstate"
OPERATOR_ADD: Final = "operator_add"
_SWITCHES_ON: Final = (
    *(OPERATOR_ADD, "operator_enable"),
    # A reading identity (M12-85): what would switch it on again, or give it what was taken away.
    *("identity_enable", "identity_set_sources", "identity_set_principals"),
)

MOST_SECONDS: Final = 2.0
LEAST_SECONDS: Final = 0.05
COMMAND: Final = math.inf
"""What is left to a command: it has no time of its own, so it waits for the most."""

_AT_ONCE: Final = "clock_timestamp()"
_OF_A_SOURCE: Final = "source_id = %(source)s AND steps @> %(step)s::jsonb"
# The one who confirmed it, or the one who asked when nobody had to: whoever it is done for.
_IN_A_NAME: Final = "coalesce(decided_by, asked_by) = %(name)s"
# Beside it, when the name is switched off (M13-25 decision 7): what would add or enable it.
_OR_ABOUT_A_NAME: Final = "(" + _IN_A_NAME + " OR steps @> ANY (%(steps)s::text[]::jsonb[]))"
_ISOLATION: Final = "SELECT current_setting('transaction_isolation')"
_BEFORE: Final = "SELECT current_setting('statement_timeout')"
_LIMIT: Final = "SELECT set_config('statement_timeout', %s, true)"


class NoTime(OperatorRequestError):
    """There is too little time left to wait for anybody. The statement was not sent."""


@dataclass(frozen=True, repr=False)
class Which:
    """The requests to end. Made by :func:`of_source`, :func:`of_collection`, :func:`in_name` and
    :func:`stopping`."""

    why: str
    source_id: UUID | None = None
    name: str | None = None
    steps: tuple[dict[str, str], ...] = ()
    """One of these is among the steps of a request that fits by its source or about a name."""

    def __repr__(self) -> str:
        return f"<Which {self.why}>"


@dataclass(frozen=True, repr=False)
class Held:
    """The rows that :func:`hold` has locked, but for the caller's own, and the seconds that are
    left of its limit; None without one."""

    others: list[int]
    left: float | None = None

    def __repr__(self) -> str:
        return f"<Held {len(self.others)}>"


def of_source(action: str, source_id: UUID) -> Which:
    """Those about this source with a step ``enable``, or ``approve``."""
    if action not in (ENABLE, APPROVE):
        raise OperatorRequestError("requests are not ended for this action")
    return Which(action, source_id=source_id, steps=({"action": action},))


def of_collection(source_id: UUID, external_id: str) -> Which:
    """Those that would reinstate this collection of this source."""
    step = {"action": REINSTATE, "collection": external_id}
    return Which(REINSTATE, source_id=source_id, steps=(step,))


def in_name(name: str) -> Which:
    """Those that are done in this name."""
    if not is_name(name):
        raise OperatorRequestError("a request is done in the name of a service identity")
    return Which(IDENTITY, name=name)


def stopping(name: str) -> Which:
    """Those that are done in this name, and those that would add or enable it."""
    steps = tuple({"action": action, "name": name} for action in _SWITCHES_ON)
    return replace(in_name(name), steps=steps)


async def _limited(
    conn: psycopg.AsyncConnection[Any], seconds: float | None, statement: str, values: Any
) -> psycopg.AsyncCursor[Any]:
    """``statement`` with this limit, and the transaction's old one set back after it."""
    if seconds is None:
        return await conn.execute(statement.encode(), values)
    if seconds < LEAST_SECONDS:
        raise NoTime("there is no time left to end requests")
    (before,) = await (await conn.execute(_BEFORE)).fetchone() or ("0",)
    await conn.execute(_LIMIT, (str(int(seconds * 1000)),))
    cursor = await conn.execute(statement.encode(), values)
    await conn.execute(_LIMIT, (before,))
    return cursor


async def hold(
    conn: psycopg.AsyncConnection[Any], which: Which, *, left: float | None, own: int | None = None
) -> Held:
    """Lock the requests that fit, in the order of their numbers, until the transaction ends.

    ``left``: the seconds that the caller has left. This and :func:`end` wait for half of them
    together, and for :data:`MOST_SECONDS` at most; under :data:`LEAST_SECONDS` :class:`NoTime`
    comes and no statement is sent. A held row is ``psycopg.errors.QueryCanceled``. :data:`COMMAND`
    for a command. None sets no limit: for a step of a request, whose transaction has its own.
    ``own`` is the number of that request: it is locked with the others and never ended."""
    limit = None if left is None else min(MOST_SECONDS, left / 2)
    if limit is not None and limit < LEAST_SECONDS:
        raise NoTime("there is no time left to end requests")
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise OperatorRequestError("requests are ended inside a transaction")
    loop = asyncio.get_running_loop()
    began = loop.time()
    row = await (await conn.execute(_ISOLATION)).fetchone()
    if row != ("read committed",):  # an older snapshot misses what committed since
        raise OperatorRequestError("requests are ended in a read committed transaction")
    if which.source_id is not None:
        fits = _OF_A_SOURCE
    else:
        fits = _OR_ABOUT_A_NAME if which.steps else _IN_A_NAME
    cursor = await _limited(
        conn,
        limit,
        "SELECT number FROM operator_requests "
        f"WHERE (state IN ('queued', 'running') AND {fits}) OR number = %(own)s::bigint "
        "ORDER BY number FOR UPDATE",
        {
            "source": which.source_id,
            "step": json.dumps(list(which.steps[:1])),
            "steps": [json.dumps([step]) for step in which.steps],
            "name": which.name,
            "own": own,
        },
    )
    others = [number for (number,) in await cursor.fetchall() if number != own]
    return Held(others, None if limit is None else limit - (loop.time() - began))


async def end(
    conn: psycopg.AsyncConnection[Any], held: Held, seen: list[str | None] | None = None
) -> int:
    """End those that could still act: how many. In the transaction of :func:`hold`, with the rest
    of its limit. Nothing is sent when it holds none. ``seen`` gets the first action of each that
    was ended."""
    if not held.others:
        return 0
    cursor = await _limited(
        conn,
        held.left,
        f"UPDATE operator_requests SET state = 'running', lease_until = {_AT_ONCE}, "
        f"started_at = coalesce(started_at, {_AT_ONCE}) WHERE number = ANY(%s) AND "
        f"((state = 'queued' AND {QUEUED_UNTIL} > {_AT_ONCE}) "
        f"OR (state = 'running' AND lease_until > {_AT_ONCE})) "
        "RETURNING steps -> 0 ->> 'action'",
        (held.others,),
    )
    actions = [action for (action,) in await cursor.fetchall()]
    if seen is not None:
        seen.extend(actions)
    return len(actions)


async def ended(conn: psycopg.AsyncConnection[Any], which: Which, held: Held) -> Ended:
    """:func:`end`, and what :class:`Ended` says of it."""
    actions: list[str | None] = []
    count = await end(conn, held, actions)
    return Ended(which, count, added=OPERATOR_ADD in actions)


@dataclass(frozen=True, repr=False)
class Ended:
    """How the ending went: how many, or the class of the error that rolled it back."""

    which: Which
    count: int = 0
    error: str | None = None
    added: bool = False
    """One of them was to add an identity."""

    def __repr__(self) -> str:
        return f"<Ended {self.count}>"

    def record(self) -> None:
        """Once the transaction is committed. Nothing when there was no request to end."""
        which = self.which
        about = {} if which.source_id is None else {"source_id": str(which.source_id)}
        fields: dict[str, object] = {"why": which.why, **about}
        if self.error is not None:
            fields["error"] = self.error
            logger.warning("operator requests not ended", extra={"fields": fields})
        elif self.count:
            fields["count"] = self.count
            logger.info("operator requests ended", extra={"fields": fields})


async def end_or_go_on(
    conn: psycopg.AsyncConnection[Any], which: Which, *, left: float | None
) -> Ended:
    """:func:`hold` and :func:`end` in a savepoint. An error is given back and not raised, so what
    the caller switched off before is committed all the same. Not one after which the transaction
    itself is gone: then nothing is off, and it is raised."""
    try:
        async with conn.transaction():
            return await ended(conn, which, await hold(conn, which, left=left))
    except Exception as error:
        # A lost connection: psycopg would leave the caller's block without a commit or an error.
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise
        return Ended(which, error=type(error).__name__)
