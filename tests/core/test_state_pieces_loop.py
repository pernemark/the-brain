"""The reads of a large source's state do not hold the event loop (``docs/work/M12-70.md``
criterion 2): 100,000 assets on real PostgreSQL. CPU seconds of the loop's thread, without those of
the garbage collector (``listing_support.holds``), so neither the machine's load nor the tests
before this one add to them. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from brain.core.catalog import evidence, pieces, snapshot
from tests.core import state_support as state
from tests.core.listing_support import holds

pytestmark = pytest.mark.anyio

COUNT = 100_000
HELD = 0.3


async def test_neither_read_of_a_large_source_holds_the_loop(
    engine_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: no turn between two pieces. With the driver's UUIDs used as they are, a fast
    machine takes all the rows within the limit, so the turns that ``pieces`` itself makes are
    counted: one after each full piece. The loop's own turns are no measure: it turns thousands of
    times while a statement's answer is awaited."""
    made: list[None] = []

    async def turn(delay: float) -> None:
        made.append(None)
        await asyncio.sleep(delay)

    monkeypatch.setattr(pieces, "asyncio", SimpleNamespace(sleep=turn), raising=False)
    async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as conn:
        source_id = await state.new_source(conn)
        await state.assets(conn, source_id, "e", COUNT)
        await state.changes(conn, source_id, "added", "k1")
        await state.evidence(conn, source_id)
        await conn.execute("ANALYZE")
        longest: list[float] = []
        found: list[int] = []
        turns: list[int] = []
        read: Any
        for read in (snapshot.source_state, evidence.current_of_source):
            made.clear()
            async with holds() as held:
                found.append(len(await read(conn, source_id)))
            longest.append(max(held))
            turns.append(len(made))
    assert found == [COUNT, COUNT]
    assert turns == [COUNT // pieces.PIECE] * 2
    assert max(longest) <= HELD, longest
