"""Ending the requests that would undo what somebody switches off (``docs/work/M13-38.md`` decisions
1 and 5): which end, beside whom, and for how long it waits. Real PostgreSQL, synthetic data; a
barrier or a row with an old time in the place of every wait.

Mutations: ``queued`` alone; the time compared in the statement that locks, or not at all; the asker
in the place of the one who confirmed; one performer alone; not by number; the caller's own request
ended; ``lock_timeout``; no half; 0 passed on; the old limit not set back."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any

import psycopg
import pytest

from brain.core import operator_request_stop as stop
from brain.core import operator_requests as requests
from brain.core.operator_request_bounds import OperatorRequestError
from brain.core.operator_request_stop import APPROVE, COMMAND, ENABLE, Ended, Which
from tests.core.catalog.removal_support import until_blocked
from tests.core.operator_request_support import (
    ASKER,
    PERSON,
    STORED,
    TEST,
    AConn,
    everything,
    one,
    put,
    row,
    source,
    update,
)

pytestmark = pytest.mark.anyio

SWITCH_ON = {"action": "enable"}
CONFIRM = {"action": "approve", "references": ["token"]}
FOUR = [{"action": "credentials"}, CONFIRM, TEST, SWITCH_ON]
PERFORMERS = ("console", "worker", "runner")
LEFT_ALONE = [state for state in STORED if state not in ("queued", "running")]
OTHER = "somebody-else"


@pytest.fixture
async def conn(jobs_url: str) -> AsyncIterator[AConn]:
    async with await AConn.connect(jobs_url, autocommit=True) as made:
        await made.execute("TRUNCATE operator_requests RESTART IDENTITY")
        yield made


@pytest.fixture
async def others(conn: AConn, jobs_url: str) -> AsyncIterator[list[AConn]]:
    async with AsyncExitStack() as stack:
        yield [
            await stack.enter_async_context(await AConn.connect(jobs_url, autocommit=True))
            for _ in range(4)
        ]


async def ending(
    conn: AConn, which: Which, *, left: float | None = COMMAND, own: int | None = None
) -> int:
    async with conn.transaction():
        return await stop.end(conn, await stop.hold(conn, which, left=left, own=own))


async def shown(conn: AConn, number: int) -> str:
    (found,) = [each for each in await requests.list_requests(conn, None, None, 100)
                if each.number == number]  # fmt: skip
    return found.state


# --- criterion 1: which requests end --------------------------------------------------------------


@pytest.mark.parametrize("performer", PERFORMERS)
@pytest.mark.parametrize("state", ["queued", "running"])
@pytest.mark.parametrize("why", [ENABLE, APPROVE, "identity", "identity of who asked"])
async def test_one_that_can_still_act_ends(
    conn: AConn, why: str, state: str, performer: str
) -> None:
    mine = await source(conn)
    alone = {ENABLE: [SWITCH_ON], APPROVE: [CONFIRM]}.get(why, [TEST])
    person = why != "identity of who asked"
    which = {
        "identity": stop.in_name(PERSON),
        "identity of who asked": stop.in_name(ASKER),
    }.get(why) or stop.of_source(why, mine)
    about: dict[str, Any] = {"source_id": mine, "performer": performer, "needs_person": person}
    numbers = [await put(conn, state, steps=steps, **about) for steps in (alone, FOUR)]
    before = [await row(conn, number) for number in numbers]
    assert await ending(conn, which) == 2
    for number, was in zip(numbers, before, strict=True):
        assert await shown(conn, number) == "lost"
        assert await requests.extend(conn, number, performer) is False
        now = await row(conn, number)
        changed = {key for key in now if now[key] != was[key]}
        assert changed == (
            {"state", "started_at", "lease_until"} if state == "queued" else {"lease_until"}
        )
    assert await requests.take(conn, performer) is None
    assert await ending(conn, which) == 0  # and nothing is left of it


@pytest.mark.parametrize("state", LEFT_ALONE)
async def test_one_that_cannot_act_stays_as_it_is(conn: AConn, state: str) -> None:
    mine = await source(conn)
    await put(conn, state, steps=FOUR, source_id=mine)
    before = await everything(conn)
    for which in (
        *(stop.of_source(each, mine) for each in (ENABLE, APPROVE)),
        *(stop.in_name(each) for each in (PERSON, ASKER)),
    ):
        assert await ending(conn, which) == 0
    assert await everything(conn) == before


async def test_another_source_step_and_name_stay_as_they_are(conn: AConn) -> None:
    mine, other = await source(conn), await source(conn)
    for state in ("queued", "running"):
        for steps in ([SWITCH_ON], [CONFIRM], [TEST], FOUR):
            await put(conn, state, steps=steps, source_id=other)
        await put(conn, state, steps=[TEST, CONFIRM], source_id=mine)
        await put(conn, state, steps=[TEST], source_id=mine, needs_person=False)
        # A step that only names the action, and one that is none.
        await put(conn, state, steps=[{"action": "test", "why": "enable"}], source_id=mine)
        await put(conn, state, steps=[{"action": ["enable"]}, {"no": "enable"}], source_id=mine)
    before = await everything(conn)
    assert await ending(conn, stop.of_source(ENABLE, mine)) == 0
    assert await ending(conn, stop.in_name(OTHER)) == 0
    assert await everything(conn) == before


async def test_the_one_who_confirmed_counts_and_not_the_one_who_asked(conn: AConn) -> None:
    confirmed = await put(conn, "queued")
    asked = await put(conn, "queued", needs_person=False)
    before = await row(conn, confirmed)
    assert await ending(conn, stop.in_name(ASKER)) == 1
    assert (await shown(conn, asked), await row(conn, confirmed)) == ("lost", before)
    assert await ending(conn, stop.in_name(PERSON)) == 1


@pytest.mark.parametrize("yes", [True, False])
async def test_a_step_ends_the_others_and_never_its_own_request(
    conn: AConn, others: list[AConn], yes: bool
) -> None:
    """Its own is not the first, and is locked in its place (M13-25 is the first to need it)."""
    first, own, last = [await put(conn, "running") for _ in range(3)]
    if not yes:
        await update(conn, own, "lease_until = now() - interval '1 second'")
    before = [await row(conn, number) for number in (first, own, last)]
    second, watcher, *_ = others
    async with conn.transaction():
        held = await stop.hold(conn, stop.in_name(PERSON), left=None, own=own)
        waiting = asyncio.create_task(requests.extend(second, own, "console"))
        await until_blocked(watcher, second, conn)  # it is locked
        may = await requests.extend(conn, own, "console")
        assert may is yes
        if may:
            assert await stop.end(conn, held) == 2
    assert await waiting is yes
    if yes:
        states = [await shown(conn, number) for number in (first, own, last)]
        assert states == ["lost", "running", "lost"]
    else:
        assert [await row(conn, number) for number in (first, own, last)] == before


async def test_its_own_request_is_locked_whatever_it_does(conn: AConn) -> None:
    own = await put(conn, "running", steps=[TEST], needs_person=False)
    before = await row(conn, own)
    async with conn.transaction():
        held = await stop.hold(conn, stop.in_name(PERSON), left=None, own=own)
        locked = "SELECT count(*) FROM operator_requests WHERE xmax::text <> '0'"
        assert (held.others, await one(conn, locked)) == ([], 1)
        assert await stop.end(conn, held) == 0
    assert await row(conn, own) == before


# --- criterion 4: beside the performer, and beside each other -------------------------------------


async def test_a_lease_that_was_extended_and_not_committed_yet(
    conn: AConn, others: list[AConn]
) -> None:
    """By the clock it is over for everybody else, and it goes on once that is committed."""
    number = await put(conn, "lost")
    performer, watcher, *_ = others
    async with performer.transaction():
        await update(performer, number, "lease_until = now() + interval '5 minutes'")
        task = asyncio.create_task(ending(conn, stop.in_name(PERSON)))
        await until_blocked(watcher, conn, performer)
    assert await task == 1
    assert await shown(conn, number) == "lost"


async def test_one_that_ended_meanwhile_stays_as_it_is(conn: AConn, others: list[AConn]) -> None:
    number = await put(conn, "running")
    performer, watcher, *_ = others
    async with performer.transaction():
        assert await requests.finish(performer, number, "console", {"steps": []})
        task = asyncio.create_task(ending(conn, stop.in_name(PERSON)))
        await until_blocked(watcher, conn, performer)
    assert await task == 0
    assert await shown(conn, number) == "done"


async def test_the_rows_are_locked_by_their_numbers(conn: AConn, others: list[AConn]) -> None:
    """Two that end the same requests, whose rows the table has in another order: the first row that
    one waits for is the one with the lowest number."""
    numbers = [await put(conn, "running") for _ in range(3)]
    for number in numbers[:2]:  # its row goes to the end of the table
        await update(conn, number, "lease_until = lease_until + interval '1 second'")
    await conn.execute("DROP INDEX operator_requests_state_idx")  # else its order is that
    holder, second, watcher, _ = others
    try:
        async with holder.transaction():
            await update(holder, numbers[0], "lease_until = lease_until")
            task = asyncio.create_task(ending(conn, stop.in_name(PERSON)))
            await until_blocked(watcher, conn, holder)
            async with second.transaction():  # it has none of the others yet
                await second.execute(
                    "SELECT 1 FROM operator_requests WHERE number > %s FOR UPDATE NOWAIT",
                    (numbers[0],),
                )
        assert await task == 3
    finally:
        await conn.execute(
            "CREATE INDEX operator_requests_state_idx ON operator_requests (state, number)"
        )


# --- criterion 6: the limit -----------------------------------------------------------------------


async def limit_of(conn: AConn) -> str:
    return str(await one(conn, "SELECT current_setting('statement_timeout')"))


@pytest.mark.parametrize("left", [0.04, 0.09, 0.0, -1.0])
async def test_without_time_no_statement_is_sent(
    conn: AConn, left: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = await put(conn, "running")
    async with conn.transaction():
        await conn.execute("SET LOCAL statement_timeout = '77s'")
        with monkeypatch.context() as patched:

            async def execute(*_: object, **__: object) -> None:
                raise AssertionError("a statement was sent")

            patched.setattr(conn, "execute", execute)
            with pytest.raises(stop.NoTime):
                await stop.hold(conn, stop.in_name(PERSON), left=left)
        assert await limit_of(conn) == "77s"
    assert await shown(conn, number) == "running"


@pytest.mark.parametrize(
    ("left", "limit"),
    [(0.1, "50ms"), (1.0, "500ms"), (3.0, "1500ms"), (4.5, "2s"), (COMMAND, "2s"), (None, "77s")],
)
async def test_the_limit_is_half_of_what_is_left_and_no_more_than_two_seconds(
    conn: AConn, monkeypatch: pytest.MonkeyPatch, left: float | None, limit: str
) -> None:
    number = await put(conn, "running")
    seen: list[str] = []
    real = conn.execute

    async def execute(query: Any, *arguments: Any, **more: Any) -> Any:
        if "FOR UPDATE" in str(query):
            cursor = await real("SELECT current_setting('statement_timeout')")
            seen.extend(value for (value,) in await cursor.fetchall())
        return await real(query, *arguments, **more)

    async with conn.transaction():
        await conn.execute("SET LOCAL statement_timeout = '77s'")
        with monkeypatch.context() as patched:
            patched.setattr(conn, "execute", execute)
            held = await stop.hold(conn, stop.in_name(PERSON), left=left)
        assert (seen, await limit_of(conn), held.others) == ([limit], "77s", [number])


async def test_the_limit_is_for_all_rows_together(conn: AConn, others: list[AConn]) -> None:
    """Three rows, held by three that let go one after the other, each within the limit of 2
    seconds and together over it. With ``lock_timeout`` all three would be waited for."""
    numbers = [await put(conn, "running") for _ in range(3)]
    *holders, watcher = others
    for holder, number in zip(holders, numbers, strict=True):
        await holder.execute("BEGIN")
        await update(holder, number, "lease_until = lease_until")

    async def let_go() -> None:
        for holder in holders:
            await until_blocked(watcher, conn, holder)
            await asyncio.sleep(1.2)
            await holder.execute("COMMIT")

    letting = asyncio.create_task(let_go())
    async with conn.transaction():
        await conn.execute("SET LOCAL statement_timeout = '77s'")
        found = await stop.end_or_go_on(conn, stop.in_name(PERSON), left=COMMAND)
        assert (found.count, found.error) == (0, "QueryCanceled")
        assert await limit_of(conn) == "77s"
    letting.cancel()
    await asyncio.wait({letting})
    for holder in holders:
        await holder.execute("ROLLBACK")
    assert [await shown(conn, number) for number in numbers] == ["running"] * 3


async def test_the_ending_has_the_rest_of_the_same_limit(
    conn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the locking has used up its part: then nothing more is sent."""
    await put(conn, "running")
    real, seen = conn.execute, []

    async def execute(query: Any, *arguments: Any, **more: Any) -> Any:
        if "UPDATE operator_requests" in str(query):
            seen.append(int((await limit_of(conn)).removesuffix("ms")))
        return await real(query, *arguments, **more)

    async with conn.transaction():
        await real("SET LOCAL statement_timeout = '77s'")
        held = await stop.hold(conn, stop.in_name(PERSON), left=1.0)
        assert held.left is not None
        assert held.left < 0.5
        with monkeypatch.context() as patched:
            patched.setattr(conn, "execute", execute)
            with pytest.raises(stop.NoTime):
                await stop.end(conn, stop.Held(held.others, 0.04))
            assert seen == []
            assert await stop.end(conn, stop.Held(held.others, 0.4)) == 1
        assert (seen, await limit_of(conn)) == ([400], "77s")


@pytest.mark.parametrize("queued", [True, False], ids=["a request", "none"])
async def test_a_lock_on_the_whole_table(conn: AConn, others: list[AConn], queued: bool) -> None:
    """An index is built, or a migration is open: the rows can be locked, and not written.
    Mutation: the limit for the locking alone."""
    if queued:
        await put(conn, "queued")
    async with others[0].transaction():
        await others[0].execute("LOCK TABLE operator_requests IN SHARE MODE")
        async with asyncio.timeout(30), conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '77s'")
            found = await stop.end_or_go_on(conn, stop.in_name(PERSON), left=COMMAND)
            assert (found.count, found.error) == (0, "QueryCanceled" if queued else None)
            assert await limit_of(conn) == "77s"


async def test_what_was_written_before_is_committed_when_the_ending_failed(
    conn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, number = await source(conn), await put(conn, "queued")

    async def broken(*_: object) -> int:
        raise RuntimeError("CANARY")

    monkeypatch.setattr(stop, "end", broken)
    async with conn.transaction():
        await conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (mine,))
        found = await stop.end_or_go_on(conn, stop.in_name(PERSON), left=1.0)
        assert (found.count, found.error) == (0, "RuntimeError")
        assert await limit_of(conn) == "0"
    assert await one(conn, "SELECT enabled FROM sources WHERE id = %s", mine) is False
    assert await shown(conn, number) == "queued"


async def test_a_lost_connection_is_never_taken_for_a_commit(
    conn: AConn, others: list[AConn]
) -> None:
    """psycopg leaves the block of a closed connection without an error, and without a commit."""
    number, mine = await put(conn, "running"), await source(conn)
    holder, lost, *_ = others
    pid = lost.info.backend_pid
    async with holder.transaction():
        await update(holder, number, "lease_until = lease_until")

        async def switching_off() -> None:
            async with lost.transaction():
                await lost.execute("UPDATE sources SET enabled = false WHERE id = %s", (mine,))
                await stop.end_or_go_on(lost, stop.in_name(PERSON), left=COMMAND)

        task = asyncio.create_task(switching_off())
        await until_blocked(conn, lost, holder)
        await conn.execute("SELECT pg_terminate_backend(%s)", (pid,))
        with pytest.raises(psycopg.OperationalError):
            await task
    assert await one(conn, "SELECT enabled FROM sources WHERE id = %s", mine) is True


# --- calls that are a mistake, and what the records say -------------------------------------------


async def test_calls_that_are_a_mistake(conn: AConn) -> None:
    mine = await source(conn)
    with pytest.raises(OperatorRequestError):
        stop.of_source("test", mine)
    with pytest.raises(OperatorRequestError):
        stop.in_name("Not A Name")
    with pytest.raises(OperatorRequestError):
        await stop.hold(conn, stop.in_name(PERSON), left=COMMAND)  # it would lock nothing
    for level in ("REPEATABLE READ", "SERIALIZABLE"):
        async with conn.transaction():
            await conn.execute(f"SET TRANSACTION ISOLATION LEVEL {level}".encode())
            with pytest.raises(OperatorRequestError):
                await stop.hold(conn, stop.in_name(PERSON), left=COMMAND)


async def test_a_record_has_why_the_count_and_the_source_alone(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mine = await source(conn)
    here, named = stop.of_source(ENABLE, mine), stop.in_name("canary-name")
    for each in (Ended(here, 2), Ended(here), Ended(named, 1), Ended(named, error="Broken")):
        each.record()
        assert "canary" not in repr(each) + repr(each.which)
    found = [
        (r.levelname, r.getMessage(), json.dumps(getattr(r, "fields", None)))
        for r in caplog.records
        if r.name == stop.__name__
    ]
    assert found == [
        ("INFO", "operator requests ended",
         json.dumps({"why": "enable", "source_id": str(mine), "count": 2})),
        ("INFO", "operator requests ended", json.dumps({"why": "identity", "count": 1})),
        ("WARNING", "operator requests not ended",
         json.dumps({"why": "identity", "error": "Broken"})),
    ]  # fmt: skip
