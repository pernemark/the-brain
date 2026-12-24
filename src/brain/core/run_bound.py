"""``asyncio.timeout`` for a block that holds a database connection (M12-56).

A time-out cancels what the block waits for once, and what the block does after that has no bound:
on a path to PostgreSQL that has frozen, the ``ROLLBACK`` at the end of a transaction is not
answered, and psycopg then waits for its own cancel request. :func:`run_bound` cancels at the
bound, and again :data:`STEP` and twice :data:`STEP` seconds later while the block has not ended.
The first can meet a wait for something else than the database, the second then meets the
``ROLLBACK`` or a statement, and the third psycopg's own waiting, which closes the connection.

Three cancellations are a limit, not a guarantee. A block whose own cleanup takes :data:`STEP` or
more, or swallows a cancellation, uses them up, and what follows has no bound again. So does an
event loop that stands still for :data:`STEP` or more: two cancellations then arrive as one. So this
is only for a block without such a cleanup, and whose work may be cut at any ``await``. A block that
must tidy up outside the database after a cancellation (the connection test of the console) does not
use it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final

STEP: Final = 1.0
"""The seconds from one cancellation to the next. Read at call time, so a test can shorten it."""


@asynccontextmanager
async def run_bound(seconds: float | None) -> AsyncIterator[None]:
    """``TimeoutError`` when the block has not ended after ``seconds``; ``None``: no bound.

    A cancellation from outside stays a cancellation."""
    later = (None, None) if seconds is None else (seconds + STEP, seconds + 2 * STEP)
    # The outermost first: each one turns the cancellation into the time-out only when it is the
    # last that is owed one.
    async with asyncio.timeout(later[1]), asyncio.timeout(later[0]), asyncio.timeout(seconds):
        yield
