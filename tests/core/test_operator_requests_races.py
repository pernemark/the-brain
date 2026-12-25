"""Two at once on operator requests (M13-16 criterion 4): one does it, the other is told no. Two
connections; the second waits for a lock of the first, as the server says, before the first ends.
Each test has a database of its own. Real PostgreSQL, synthetic data.

Mutations: ``confirm`` without the state; the guards looking at the beginning of the transaction;
``take`` without ``SKIP LOCKED``; the count of the bounds without its lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import operator_requests as requests
from brain.core.operator_request_bounds import MAX_WAITING
from brain.core.operator_requests import Refused
from tests.core.catalog.removal_support import until_blocked
from tests.core.operator_request_support import (
    ASKER,
    DIGEST,
    ENABLE,
    PERSON,
    RESULT,
    TEST,
    AConn,
    everything,
    insert,
    put,
    row,
    rows,
    source,
    update,
)

pytestmark = pytest.mark.anyio

Act = Callable[[AConn, int], Awaitable[object]]
CONFIRM: Act = lambda c, n: requests.confirm(c, n, PERSON, None)  # noqa: E731


@dataclass
class Pair:
    first: AConn
    second: AConn
    watcher: AConn

    async def one_after_the_other(
        self,
        first: Callable[[AConn], Awaitable[Any]],
        second: Callable[[AConn], Awaitable[Any]],
        meanwhile: Callable[[AConn], Awaitable[Any]] | None = None,
    ) -> tuple[Any, Any]:
        """``second`` begins while ``first`` has not committed, and waits for it; ``meanwhile`` is
        what the first transaction does while it waits."""
        async with self.first.transaction():
            did = await first(self.first)
            task = asyncio.create_task(self._in_transaction(second))
            await until_blocked(self.watcher, self.second, self.first)
            if meanwhile is not None:
                await meanwhile(self.first)
        return did, await task

    async def _in_transaction(self, act: Callable[[AConn], Awaitable[Any]]) -> Any:
        async with self.second.transaction():
            return await act(self.second)


@pytest.fixture
async def pair(engine_url: str) -> AsyncIterator[Pair]:
    conns = [await AConn.connect(engine_url, autocommit=True) for _ in range(3)]
    try:
        for conn in conns:
            await conn.execute("SET statement_timeout = '30s'")  # never decides a test that passes
        yield Pair(*conns)
    finally:
        for conn in conns:
            await conn.close()


def held(number: int) -> Callable[[AConn], Awaitable[Any]]:
    """The first has the row, and has changed nothing."""
    return lambda conn: rows(
        conn, "SELECT 1 FROM operator_requests WHERE number = %s FOR UPDATE", number
    )


async def outcome(asking: Awaitable[Any]) -> Any:
    try:
        return (await asking).number
    except Refused as exc:
        return exc.code, exc.number


def asking(source_id: UUID | None, *steps: Any) -> Callable[[AConn], Awaitable[Any]]:
    return lambda conn: outcome(
        requests.ask(
            conn,
            channel="mcp",
            asked_by=ASKER,
            steps=list(steps),
            source_id=source_id,
            settings_digest=None if source_id is None else DIGEST,
            unconfirmed=False,
        )
    )


DECISIONS: dict[str, tuple[Act, str]] = {
    "confirm": (CONFIRM, "queued"),
    "reject": (lambda c, n: requests.reject(c, n, PERSON), "rejected"),
    "withdraw": (lambda c, n: requests.withdraw(c, n, ASKER), "withdrawn"),
}


@pytest.mark.parametrize("loser", DECISIONS)
@pytest.mark.parametrize("winner", DECISIONS)
async def test_one_decision(pair: Pair, winner: str, loser: str) -> None:
    number = await put(pair.watcher, "waiting")
    (first, state), (second, _) = DECISIONS[winner], DECISIONS[loser]
    assert await pair.one_after_the_other(
        lambda c: first(c, number), lambda c: second(c, number)
    ) == (True, False)
    assert (await row(pair.watcher, number))["state"] == state


@pytest.mark.parametrize("name", DECISIONS)
async def test_a_decision_that_waited_until_the_time_was_over(pair: Pair, name: str) -> None:
    """Its transaction began in time. The owner of the server moves the time, past the trigger."""
    number = await put(pair.watcher, "waiting")

    async def expire(conn: AConn) -> None:
        await conn.execute("SET LOCAL session_replication_role = replica")
        await update(conn, number, "expires_at = clock_timestamp()")

    act, _ = DECISIONS[name]
    _, done = await pair.one_after_the_other(held(number), lambda c: act(c, number), expire)
    assert done is False
    assert (await row(pair.watcher, number))["state"] == "waiting"


async def test_a_lease_that_ended_while_its_performer_waited(pair: Pair) -> None:
    number = await put(pair.watcher, "running")

    async def end(conn: AConn) -> None:
        await update(conn, number, "lease_until = clock_timestamp()")

    _, done = await pair.one_after_the_other(
        held(number), lambda c: requests.extend(c, number, "console"), end
    )
    assert done is False


async def test_one_start_and_one_end(pair: Pair) -> None:
    number = await put(pair.watcher, "queued")
    first, second = await pair.one_after_the_other(
        lambda c: requests.start(c, number, "console"),
        lambda c: requests.start(c, number, "console"),
    )
    assert (first.number, second) == (number, None)
    assert await pair.one_after_the_other(
        lambda c: requests.finish(c, number, "console", RESULT),
        lambda c: requests.fail(c, number, "console", "busy", None),
    ) == (True, False)
    assert (await row(pair.watcher, number))["state"] == "done"


@pytest.mark.parametrize("count", [1, 2])
async def test_two_that_take(pair: Pair, count: int) -> None:
    """The second does not wait: it gets another one, or none."""
    numbers = [await put(pair.watcher, "queued") for _ in range(count)]
    await pair.second.execute("SET lock_timeout = '5s'")  # the end of one that waits
    async with pair.first.transaction():
        first = await requests.take(pair.first, "console")
        second = await requests.take(pair.second, "console")
    taken = [None if each is None else each.number for each in (first, second)]
    assert taken == [*numbers, None][:2]
    assert await requests.take(pair.second, "console") is None


async def test_two_that_ask_for_one_source(pair: Pair) -> None:
    one_source = await source(pair.watcher)
    for steps in ([ENABLE], [TEST]):  # with a person and without
        first, second = await pair.one_after_the_other(
            asking(one_source, *steps), asking(one_source, *steps)
        )
        assert second == ("already_waiting", first)
    assert len(await everything(pair.watcher)) == 2


async def test_the_twentieth_and_the_twenty_first(pair: Pair) -> None:
    for _ in range(MAX_WAITING - 1):
        await insert(pair.watcher)
    ask = asking(None, {"action": "purge"})
    first, second = await pair.one_after_the_other(ask, ask)
    assert isinstance(first, int)
    assert second == ("too_many_requests", None)
    assert await requests.count_waiting(pair.watcher) == MAX_WAITING


async def test_a_refused_one_gives_the_lock_back(pair: Pair) -> None:
    """The first is rolled back, so the second is the first."""
    ask = asking(None, {"action": "purge"})

    task: asyncio.Task[Any] | None = None
    async with pair.first.transaction() as undone:
        await ask(pair.first)
        task = asyncio.create_task(pair._in_transaction(ask))
        await until_blocked(pair.watcher, pair.second, pair.first)
        raise psycopg.Rollback(undone)
    assert task is not None
    number = await task
    assert [found["number"] for (found,) in await everything(pair.watcher)] == [number]
