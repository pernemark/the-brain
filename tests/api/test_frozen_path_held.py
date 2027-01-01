"""What a run holds after a freeze, and what ends it (M12-56 criteria 3 and 6 of
``docs/work/M12-56.md``). Real PostgreSQL behind ``brain.testing.freezing_proxy``; synthetic data.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import Request, Response
from psycopg.pq import TransactionStatus

from brain.api.hold_bound import HoldBound
from brain.api.read_store import READS_MAX
from brain.api.run_reads import RunSnapshot, read_in_run
from tests.api.frozen_support import LIMIT, Frozen, frozen_app, timed
from tests.api.item_support import Item, item_world

pytestmark = pytest.mark.anyio

END = b"ROLLBACK"
SESSION = (
    b"SELECT current_setting('statement_timeout'), current_setting('transaction_isolation'),"
    b" current_setting('transaction_read_only')"
)


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[tuple[Frozen, Item]]:
    async with item_world(db_url) as made:
        item = await made.item()
        async with frozen_app(
            db_url, tmp_path, made.extraction.store, database_pool_max=READS_MAX
        ) as app:
            yield app, item


async def until(condition: Any) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.001)


async def session(app: Frozen) -> tuple[str, ...]:
    async with app.factory() as conn:
        assert conn.info.transaction_status == TransactionStatus.IDLE
        row = await (await conn.execute(SESSION)).fetchone()
        assert row is not None
        return tuple(row)


async def test_nothing_is_held_after_the_runs_have_ended(world: tuple[Frozen, Item]) -> None:
    """3: as many runs as there are slots and places; then, the path still frozen, no place is
    held, and a further run gets its slot and, once the path is back, its answer."""
    app, item = world
    path = f"/read/{item.asset}"
    await app.warm(path)
    before = await session(app)
    app.store.stuck = True
    held = [asyncio.create_task(timed(app.proxy, app.get(path))) for _ in range(READS_MAX)]
    await until(lambda: app.store.waiting == READS_MAX)
    app.proxy.freeze()
    assert [status for status, _ in await asyncio.gather(*held)] == [503] * READS_MAX
    assert app.factory.open == 0
    app.store.release()  # what the runs left behind: a request to the store, not to the database
    borrowed = app.factory.borrowed
    app.reads.configure(run_timeout=30.0)  # it is to answer: no frozen run any more
    further = asyncio.create_task(app.get(path))
    await until(lambda: app.factory.borrowed > borrowed)  # it has its slot
    app.proxy.thaw()
    assert (await further).status_code == 200
    for _ in range(READS_MAX):
        assert await session(app) == before
    assert before == ("0", "read committed", "off")


async def test_the_slot_is_given_back_after_the_connection(world: tuple[Frozen, Item]) -> None:
    """3 and 7: while the ending of a run waits, its slot is taken."""
    app, _ = world
    slots = HoldBound(1, 30)
    open_at_release: list[int] = []

    @asynccontextmanager
    async def admitted() -> AsyncIterator[None]:
        async with slots.slot():
            try:
                yield
            finally:
                open_at_release.append(app.factory.open)

    async def nothing(run: RunSnapshot) -> dict[str, str]:
        return {}

    async def route(request: Request, response: Response) -> dict[str, str]:
        return await read_in_run(request, response, nothing, admission=lambda _caller: admitted())

    app.reads.app.add_api_route("/_test/admitted", route, methods=["GET"])
    app.proxy.freeze_at(END)
    status, _ = await timed(app.proxy, app.get("/_test/admitted"))
    assert (status, open_at_release) == (503, [0])


async def test_a_run_cancelled_during_the_ending_stays_cancelled(
    world: tuple[Frozen, Item],
) -> None:
    """6: the client or the shutdown cancels while the bound is ending the run."""
    app, item = world
    app.store.stuck = True
    before = asyncio.all_tasks()
    asked = asyncio.create_task(app.get(f"/read/{item.asset}"))
    await app.store.entered.wait()
    ending = app.proxy.watch(END)  # sent once the bound has cancelled the wait for the blob
    app.proxy.freeze()
    async with asyncio.timeout(LIMIT):
        await ending.wait()
    asked.cancel()
    done, _ = await asyncio.wait({asked}, timeout=LIMIT)
    assert done
    assert asked.cancelled()
    assert (app.timeouts(), app.factory.open) == (0, 0)
    app.store.release()
    app.proxy.thaw()
    async with asyncio.timeout(10):
        while left := {
            task
            for task in asyncio.all_tasks() - before
            if "FreezingProxy" not in repr(task) and "AsyncConnectionPool" not in repr(task)
        }:
            await asyncio.sleep(0.01)
    assert not left
