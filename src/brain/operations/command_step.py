"""What the commands for identities and collections share with the steps of requests that do the
same (``docs/work/M13-25.md`` decisions 5 and 7). Such a function is told the step it runs in, or
None for the command.

**Records wait for the commit.** In a step the transaction of a function is a savepoint, so what
it has to record is kept in the :class:`Step` and written by whoever commits.

**Ending the requests that would undo a switching off** comes before the lock of the identity or
of the collection: the lock order is the source, then the requests, then that row. A step locks its
own request with the others, in one statement ordered by number, and then extends its lease.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

import psycopg
from psycopg.pq import TransactionStatus

from brain.core import operator_request_stop as request_stop
from brain.core.operator_request_stop import COMMAND, LEAST_SECONDS, MOST_SECONDS, Ended, Which

Conn = psycopg.AsyncConnection[object]


class Stopped(Exception):
    """The step's request is no longer this performer's: nothing is done."""


@dataclass(frozen=True)
class Record:
    """A record of what was changed, once that is committed."""

    logger: logging.Logger
    message: str
    fields: Mapping[str, object] = field(default_factory=dict)
    level: int = logging.INFO

    def write(self, **more: object) -> None:
        fields = {**self.fields, **more}
        extra = {"fields": fields} if fields else None
        self.logger.log(self.level, self.message, extra=extra)


@dataclass
class Step:
    """The step of a request that a function runs in. ``number``: its request. ``extend`` extends
    its lease, in the transaction of the caller, or raises :class:`Stopped`."""

    number: int
    extend: Callable[[], Awaitable[None]]
    records: list[Record] = field(default_factory=list)
    ended: list[Ended] = field(default_factory=list)

    def committed(self, **more: object) -> None:
        """Write what was kept. ``more``: what every record of the request says."""
        for record in self.records:
            record.write(**more)
        for each in self.ended:
            each.record()


def keep(record: Record, step: Step | None) -> None:
    """Write it now, or keep it for the step's commit."""
    if step is None:
        record.write()
    else:
        step.records.append(record)


async def end_requests(
    conn: psycopg.AsyncConnection[object], which: Which, step: Step | None
) -> Ended:
    """End the requests that fit, in the caller's READ COMMITTED transaction and in a savepoint of
    it. An error is given back and not raised, so that what the caller switches off all the same is
    committed. A step has its lease extended in any case, or :class:`Stopped` comes."""
    if step is None:
        return await request_stop.end_or_go_on(conn, which, left=COMMAND)
    try:
        async with conn.transaction():
            held = await request_stop.hold(conn, which, left=COMMAND, own=step.number)
            await step.extend()
            return await request_stop.ended(conn, which, held)
    except Stopped:
        raise
    except Exception as error:
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise
        await step.extend()
        return Ended(which, error=type(error).__name__)


async def limit_to_rest(conn: Conn, began: float, now: float) -> None:
    """Each statement of the transaction from here on has what is left of the limit that began at
    ``began``."""
    left = max(LEAST_SECONDS, MOST_SECONDS - (now - began))
    await conn.execute(
        "SELECT set_config('statement_timeout', %s, true)", (str(math.ceil(left * 1000)),)
    )
