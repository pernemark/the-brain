"""The rows of a statement that may be as many as a source has assets, taken in pieces
(``docs/work/M12-70.md``): the rows are turned into values ``PIECE`` at a time, with a turn of the
event loop between two pieces, so a long answer does not keep the loop from its other work.

The driver holds the whole answer before the first piece is taken (no cursor on the server), so the
rows are those of the one statement, whatever commits meanwhile.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import psycopg

PIECE = 1000


async def mapped[K, V](
    cursor: psycopg.AsyncCursor[Any], entry: Callable[[tuple[Any, ...]], tuple[K, V]]
) -> dict[K, V]:
    """``entry`` of every row, as a mapping that is handed over only when it is whole. A
    cancellation at a turn ends the call; the caller's transaction ends it in the database."""
    found: dict[K, V] = {}
    while True:
        rows = await cursor.fetchmany(PIECE)
        found.update(map(entry, rows))
        if len(rows) < PIECE:
            return found
        await asyncio.sleep(0)
