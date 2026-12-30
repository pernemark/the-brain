"""A client that leaves keeps its place until its call has ended (M10-16, ``docs/work/M10-16.md``
criteria 1 to 3 and 5): the pool bounds what runs in the database, in both protocols. Real
PostgreSQL, the service's own pool, a real socket. Synthetic data only. Criterion 4 is in
``test_limits_and_failures.py``."""

from __future__ import annotations

import logging
from typing import Any

import psycopg
import pytest

from tests.api.run_support import new_service
from tests.mcp.leave_support import Leaving, leaving
from tests.mcp.support import Headers
from tests.mcp.test_limits_and_failures import said
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

POOL = 3
CLIENTS = 12
PLACES = {"search": 1, "related": POOL, "read": 2}
"""The calls of each tool that hold a connection at once: ``searches_max``, the pool and
``READS_MAX``."""
BOUND = 60
"""A hold bound that no statement of these tests meets."""
CANARY = "LEAKCANARYM1016"


async def callers(world: Leaving, tool: str) -> list[Headers | None]:
    """Who calls ``tool``, in turn. ``related`` has one walk at a time for each identity
    (M10-21), so as many services as the pool has places; the other tools are alice's."""
    if tool != "related":
        return [None]
    found = await world.db.watch.execute(
        "SELECT source_id FROM assets WHERE id = %s", (world.asset,)
    )
    row = await found.fetchone()
    assert row is not None
    names = [f"leaves-{number}" for number in range(POOL)]
    for name in names:
        await new_service(world.db.watch, name, [row[0]], (ALICE,))
    return [world.mcp.bearer(name, "service") for name in names]


async def leave(
    world: Leaving, tool: str, mode: str, clients: int, who: list[Headers | None]
) -> None:
    """``clients`` clients ask and leave, one after the other: each once its statement waits for
    the lock, or, when no place is free, once its call has reached the read API."""
    for number in range(1, clients + 1):
        _, before = await world.db.look()
        free = world.pool.held < PLACES[tool]
        async with world.client(tool, mode, headers=who[(number - 1) % len(who)]):
            await world.arrived(number)
            if free:
                await world.waits(before + 1)
        await world.healthy()


@pytest.mark.parametrize("tool", PLACES)
async def test_what_runs_in_the_database_is_bounded_by_the_pool(tool: str, mode: str) -> None:
    async with leaving(database_pool_max=POOL, api_run_timeout_seconds=BOUND) as world:
        who = await callers(world, tool)  # before the lock, which its writes would wait for
        await world.db.hold()
        await leave(world, tool, mode, CLIENTS, who)
        active, waiting = await world.db.look()
        assert (active, waiting, world.db.most) == (PLACES[tool],) * 3
        assert world.db.most <= POOL

        # 2: others are served meanwhile.
        url = world.made.world.connect.url
        async with await psycopg.AsyncConnection.connect(url) as other:
            assert (await (await other.execute("SELECT 1")).fetchone()) == (1,)
        await world.healthy()

        # 3: afterwards nothing is lost.
        await world.db.release()
        await world.ended()
        for name in PLACES:
            assert not (await world.mcp.call(name, world.arguments(name), mode=mode)).error
        # `related` needs three callers for three places; for that tool they are registered.
        first, second, third = who if tool == "related" else await callers(world, "related")
        await world.db.hold()  # every place of the pool is there: `related` takes all of them
        async with (
            world.client("related", mode, headers=first) as one,
            world.client("related", mode, headers=second) as two,
            world.client("related", mode, headers=third) as three,
        ):
            await world.waits(POOL)
            await world.db.release()
            for task in (one, two, three):
                assert not (await task).json()["result"]["isError"]
        await world.ended()


def quiet(caplog: pytest.LogCaptureFixture, *secrets: str) -> None:
    """No exception, no traceback and nothing of the request in any record."""
    logged = said(caplog)
    assert not [record for record in caplog.records if record.exc_info or record.stack_info]
    assert "Traceback" not in logged
    for secret in secrets:
        assert secret not in logged, next(line for line in logged.splitlines() if secret in line)


async def test_a_client_that_leaves_writes_nothing(
    mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 5, at ``DEBUG``: a call that ends after its client has gone, and then one that
    meets its time limit, which writes the one line it writes for a client that waits."""
    settings: dict[str, Any] = {"database_pool_max": POOL, "api_run_timeout_seconds": 2}
    async with leaving(title=f"{CANARY}title", **settings) as world:
        token = world.mcp.token()
        sent = [
            ("Authorization", f"Bearer {token}"),
            ("X-Extra", f"{CANARY}header"),
            ("User-Agent", f"{CANARY}agent"),
        ]
        search = {"query": f"needle {CANARY}query"}

        async def ask_and_leave(tool: str, number: int) -> None:
            arguments = search if tool == "search" else None
            async with world.client(tool, mode, arguments, sent):
                await world.arrived(number)
                await world.waits(1)
            await world.healthy()

        caplog.set_level(logging.DEBUG)
        caplog.clear()
        for number, tool in enumerate(PLACES, 1):
            await world.db.hold()
            await ask_and_leave(tool, number)
            await world.db.release()
            await world.ended()
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
        quiet(caplog, CANARY, token, "user/alice")

        caplog.clear()
        await world.db.hold()
        await ask_and_leave("related", len(PLACES) + 1)
        await world.ended()  # the lock is still held: the statement's time limit ends it
        worse: list[tuple[str, str, Any]] = [
            (record.name, record.getMessage(), record.__dict__.get("fields"))
            for record in caplog.records
            if record.levelno >= logging.WARNING
        ]
        assert worse in (
            [("brain.api.run_reads", "run read unavailable", {"error": name})]
            for name in ("QueryCanceled", "TimeoutError")
        )
        quiet(caplog, CANARY, token, "user/alice")
