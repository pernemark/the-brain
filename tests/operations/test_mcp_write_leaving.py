"""A client of a tool that writes leaves, and statements that were lost (``docs/work/M13-17.md``,
the first amendment, point 2, and the second, point 2). By ASGI against the real app and real
PostgreSQL. The test holds what the write waits for: a lock before it, or one that a trigger takes
while the commit runs. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest

from brain.core import own_task
from brain.operations import draft_bounds, mcp_limits, mcp_server, operator_tools_policy
from tests.operations.console_support import LIST
from tests.operations.console_write_support import Bench
from tests.operations.mcp_support import identities
from tests.operations.mcp_write_support import WRITES, Doors, doors
from tests.operations.support import AConn
from tests.operations.test_leaving_clients import Cancel, Leaver, lose
from tests.operations.unconfirmed_support import until_a_lock

pytestmark = pytest.mark.anyio

TOOLS = ("add_source", "edit_source", "disable_source")
EACH = pytest.mark.parametrize("tool", TOOLS)
AT_THE_COMMIT = 4711
_TRIGGER = f"""
CREATE FUNCTION at_the_commit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_advisory_xact_lock({AT_THE_COMMIT}); RETURN NULL; END $$;
CREATE CONSTRAINT TRIGGER at_the_commit AFTER INSERT OR UPDATE ON sources
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION at_the_commit();
"""
_SOURCES = "SELECT name, config->>'n', enabled FROM sources ORDER BY name"


@pytest.fixture(autouse=True)
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """What was cancelled is not cancelled again while the test looks, however long that takes."""
    monkeypatch.setattr(own_task, "LEFT", 1e6)


@pytest.fixture
def cancels(monkeypatch: pytest.MonkeyPatch) -> Callable[[Cancel], None]:
    """Puts something in the place of psycopg's cancel request."""

    def put(instead: Cancel) -> None:
        monkeypatch.setattr(psycopg.AsyncConnection, "_try_cancel", instead)

    return put


class Gate:
    """The cancel request reaches the server when it is let go."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.go = asyncio.Event()
        self._real: Callable[..., Awaitable[None]] = psycopg.AsyncConnection._try_cancel

    async def __call__(self, conn: Any, **more: Any) -> None:
        self.asked.set()
        await self.go.wait()
        await self._real(conn, **more)

    def method(self) -> Cancel:
        async def cancel(conn: Any, **more: Any) -> None:
            await self(conn, **more)

        return cancel


@asynccontextmanager
async def held(bench: Bench, *, at_the_commit: bool, tool: str) -> AsyncIterator[AConn]:
    """What the write of ``tool`` waits for, in a transaction of another session."""
    async with await bench.connection() as other:
        if at_the_commit:
            await other.execute("SELECT pg_advisory_lock(%s)", (AT_THE_COMMIT,))
            yield other
            await other.execute("SELECT pg_advisory_unlock_all()")
            return
        async with other.transaction():
            await other.execute("SELECT pg_advisory_xact_lock(%s)", (draft_bounds._LOCK_KEY,))
            await other.execute("SELECT 1 FROM sources FOR UPDATE")
            yield other


async def prepared(both: Doors, tool: str) -> tuple[dict[str, Any], tuple[Any, ...]]:
    """The arguments of a call, and the rows once it has been done."""
    source = await both.add("draft", {"n": "1"})
    await both.bench.conn.execute("UPDATE sources SET enabled = true")
    if tool == "add_source":
        return both.bench.definition("more", {"n": "2"}), (
            ("draft", "1", True),
            ("more", "2", False),
        )
    if tool == "edit_source":
        arguments = both.bench.edit_by_a_client(source, {"n": "2"})
        return {"source": source["id"], **arguments}, (("draft", "2", True),)
    return {"source": source["id"]}, (("draft", "1", False),)


async def no_lock_and_no_connection(both: Doors) -> None:
    assert both.server.connections.active == 0
    await both.bench.conn.execute("SELECT 1 FROM sources FOR UPDATE NOWAIT")
    taken = await both.bench.rows(
        "SELECT count(*) FROM pg_locks AS l JOIN pg_database AS d ON d.oid = l.database "
        "WHERE l.locktype = 'advisory' AND d.datname = current_database()"
    )
    assert taken == [(0,)]


def calls(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    found = [each.__dict__["fields"] for each in caplog.records if each.msg == "tool call"]
    return [(each["tool"], each["outcome"]) for each in found]


@pytest.mark.parametrize("at_the_commit", [False, True], ids=["before", "at the commit"])
@EACH
async def test_a_write_whose_client_leaves_is_there_as_a_whole_or_not_at_all(
    bench: Bench,
    tool: str,
    at_the_commit: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The server cancels what waits, a commit too: then nothing is written. Its place among the
    writes, and that of an added source, stays taken."""
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(mcp_limits, "WRITES_A_MINUTE", 2)  # the first is the draft's own
    async with doors(bench, limits=True) as both:
        arguments, _ = await prepared(both, tool)
        await bench.conn.execute(_TRIGGER.encode())
        before = await bench.everything()
        async with held(bench, at_the_commit=at_the_commit, tool=tool):
            leaver = Leaver(both.server, arguments, tool)
            await until_a_lock(bench.conn)
            leaver.leave()
            async with asyncio.timeout(30):
                await leaver.task
        await no_lock_and_no_connection(both)
        assert await bench.everything() == before
        assert calls(caplog)[-1] == (tool, "cancelled")
        if tool != "disable_source":
            assert (await both.call(tool, **arguments)).text.startswith("rate_limited ")
        assert len(both.server.asked) == 2  # nothing is repeated by itself


@EACH
async def test_a_commit_that_goes_through_after_the_client_has_left(
    bench: Bench,
    tool: str,
    monkeypatch: pytest.MonkeyPatch,
    cancels: Callable[[Cancel], None],
) -> None:
    """The cancel request comes too late. Until the work has ended its place is taken."""
    async with doors(bench) as both:
        arguments, after = await prepared(both, tool)
        await bench.conn.execute(_TRIGGER.encode())
        gate = Gate()
        async with held(bench, at_the_commit=True, tool=tool):
            leaver = Leaver(both.server, arguments, tool)
            await until_a_lock(bench.conn)
            cancels(gate.method())
            leaver.leave()
            await gate.asked.wait()
            assert not leaver.task.done()
            assert both.server.connections.active == 1
            await place_is_taken(both, tool, arguments, monkeypatch)
        async with asyncio.timeout(30):
            while tuple(await bench.rows(_SOURCES)) != after:
                await asyncio.sleep(0.01)
        gate.go.set()
        await leaver.task
        await no_lock_and_no_connection(both)
        assert tuple(await bench.rows(_SOURCES)) == after
        monkeypatch.setattr(mcp_limits, "AT_ONCE", 1)
        monkeypatch.setattr(mcp_limits, "STOPS_AT_ONCE", 1)
        assert not (await both.call("list_sources")).error
        (source_id, *_) = (await bench.rows("SELECT id FROM sources"))[0]
        await both.ok("disable_source", source=str(source_id))


async def place_is_taken(
    both: Doors, tool: str, arguments: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(mcp_limits, "AT_ONCE", 1)
        told = await both.call("list_sources")
        assert told.text == "rate_limited 1" or tool == "disable_source"
    if tool == "disable_source":
        assert (await both.call(tool, **arguments)).text == "rate_limited 1"
        with monkeypatch.context() as patched:
            patched.setattr(mcp_limits, "STOPS_AT_ONCE", 1)
            patched.setattr(mcp_limits, "STOPS_WAITING", 0)
            other = "00000000-0000-4000-8000-000000000000"
            assert (await both.call(tool, source=other)).text == "rate_limited 1"


@pytest.mark.parametrize("outcome", ["refused", "disabled", "left", "unavailable"])
async def test_the_place_of_an_added_source(
    bench: Bench, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that was refused gives it back; of one whose client has left, or that failed at its
    commit, nobody knows."""
    monkeypatch.setattr(mcp_limits, "ADDED_AN_HOUR", 1)
    async with doors(bench, limits=True) as both:
        wanted = bench.definition("more", {})
        if outcome == "refused":
            assert await both.refused("add_source", **{**wanted, "schedule": "x"}) == "invalid"
            assert not (await both.call("add_source", **wanted)).error
        elif outcome == "disabled":  # the caller is refused, before anything is looked at
            await bench.conn.execute("UPDATE service_identities SET enabled = false")
            assert (await both.server.raw_call("add_source", wanted)).status_code == 403
            await identities(bench.conn)
            assert not (await both.call("add_source", **wanted)).error
        elif outcome == "unavailable":
            fails = _TRIGGER.replace("PERFORM pg_advisory", "PERFORM 1 / 0; PERFORM pg_advisory")
            await bench.conn.execute(fails.encode())
            assert (await both.call("add_source", **wanted)).text == "unavailable"
            assert await bench.rows(_SOURCES) == []
            await bench.conn.execute("DROP FUNCTION at_the_commit CASCADE")
        else:
            async with held(bench, at_the_commit=False, tool="add_source"):
                leaver = Leaver(both.server, wanted, "add_source")
                await until_a_lock(bench.conn)
                leaver.leave()
                await leaver.task
            assert await bench.rows(_SOURCES) == []
        told = await both.call("add_source", **{**wanted, "name": "third"})
        assert told.text.startswith("rate_limited ")
        assert not (await both.call("check_source", **bench.definition("third"))).error


async def test_the_stop_goes_through_when_every_other_limit_is_used_up(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CALLS_A_MINUTE", "WRITES_A_MINUTE", "ADDED_AN_HOUR"):
        monkeypatch.setattr(mcp_limits, name, 1)
    async with doors(bench, limits=True) as both:
        source = await both.add("draft")
        await bench.conn.execute("UPDATE sources SET enabled = true")
        for tool in ("list_sources", "unapprove_source"):
            arguments = {} if tool == "list_sources" else {"source": source["id"]}
            assert (await both.call(tool, **arguments)).text.startswith("rate_limited ")
        monkeypatch.setattr(mcp_limits, "AT_ONCE", 0)
        for _ in range(2):
            await both.one("disable_source", source)
        assert await bench.rows("SELECT enabled FROM sources") == [(False,)]


@pytest.mark.parametrize("tool", WRITES)
async def test_which_tools_have_the_limit_of_the_writes(
    bench: Bench, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_limits, "WRITES_A_MINUTE", 1)
    async with doors(bench, limits=True) as both:
        source = await both.add("draft", {"a": 1})
        arguments = {
            "add_source": bench.definition("more"),
            "edit_source": {
                "source": source["id"],
                **both.bench.edit_by_a_client(source, {"a": 2}),
            },
        }.get(tool, {"source": source["id"]})
        told = await both.call(tool, **arguments)
        assert told.text.startswith("rate_limited ") is (tool != "disable_source"), told.text


async def test_whatever_does_more_than_read_counts_as_a_write(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tools of the kind that a person confirms too, which are not built yet."""
    monkeypatch.setattr(mcp_limits, "WRITES_A_MINUTE", 1)
    async with doors(bench, limits=True) as both:
        for _ in range(2):
            assert not (await both.call("list_sources")).error
        kinds = {**operator_tools_policy.KINDS, "list_sources": operator_tools_policy.PERSON}
        monkeypatch.setattr(mcp_server, "KINDS", kinds)
        assert not (await both.call("list_sources")).error
        assert (await both.call("list_sources")).text.startswith("rate_limited ")


# --- statements that were lost --------------------------------------------------------------------


async def lost_by(both: Doors, tool: str, arguments: dict[str, Any]) -> None:
    """A call whose client leaves and whose connection breaks while its statement waits."""
    before = await waiting(both.bench.conn)  # what was lost waits on
    asked = len(both.server.asked)
    leaver = Leaver(both.server, arguments, tool)
    async with asyncio.timeout(30):
        while len(both.server.asked) == asked:
            await asyncio.sleep(0.01)
        while await waiting(both.bench.conn) <= before:
            await asyncio.sleep(0.01)
    leaver.leave()
    await leaver.task


async def waiting(conn: AConn) -> int:
    cursor = await conn.execute(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND datname = current_database()"
    )
    ((number,),) = await cursor.fetchall()
    return int(number)


async def test_four_lost_statements_of_other_tools_do_not_hold_back_the_stop(
    bench: Bench, cancels: Callable[[Cancel], None]
) -> None:
    async with doors(bench) as both:
        source = await both.bench.ready(on=True)
        async with await bench.connection() as other, other.transaction():
            await other.execute("LOCK TABLE coverage_items IN ACCESS EXCLUSIVE MODE")
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(psycopg.AsyncConnection, "_try_cancel", lose)
                for _ in range(4):
                    await lost_by(both, "list_gaps", {})
            assert (await both.call("list_sources")).text == "rate_limited 1"
            assert (await both.one("disable_source", source))["source"]["state"] == "draft"
            assert (await both.server.console.get(LIST)).status_code == 200


async def test_a_lost_stop_takes_one_of_its_own_places(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_limits, "AT_ONCE", 1)
    async with doors(bench) as both:
        first, second = [await both.bench.add(name) for name in ("a", "b")]
        async with await bench.connection() as other, other.transaction():
            await other.execute("SELECT 1 FROM sources WHERE name = 'a' FOR UPDATE")
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(psycopg.AsyncConnection, "_try_cancel", lose)
                await lost_by(both, "disable_source", {"source": first["id"]})
            assert not (await both.call("list_sources")).error  # none of the others' places
            assert not (await both.call("disable_source", source=second["id"])).error
            monkeypatch.setattr(mcp_limits, "STOPS_AT_ONCE", 1)
            monkeypatch.setattr(mcp_limits, "STOPS_WAITING", 0)
            assert (await both.call("disable_source", source=second["id"])).text == (
                "rate_limited 1"
            )


async def test_a_barrier_holds_two_of_fourteen_stops(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 4 as the first amendment has it: two run, ten wait without a connection, two are
    refused, the page goes on, and all that waited end."""
    async with doors(bench) as both:
        found = [await both.bench.add(f"wiki{number}") for number in range(14)]
        await bench.conn.execute("UPDATE sources SET enabled = true")
        async with await bench.connection() as other, other.transaction():
            await other.execute("SELECT 1 FROM sources FOR UPDATE")
            borrows = both.server.connections.borrows
            asked = [
                asyncio.create_task(both.call("disable_source", source=each["id"]))
                for each in found
            ]
            async with asyncio.timeout(30):
                while sum(task.done() for task in asked) < 2 or await waiting(bench.conn) < 2:
                    await asyncio.sleep(0.01)
            refused = [task.result().text for task in asked if task.done()]
            assert refused == ["rate_limited 1"] * 2
            assert (both.server.connections.active, await waiting(bench.conn)) == (2, 2)
            assert both.server.connections.borrows == borrows + 2
            assert (await both.server.console.get(LIST)).status_code == 200
        ended = await asyncio.gather(*asked)
        assert [told.error for told in ended].count(False) == 12
        states = {json.loads(told.text)["source"]["state"] for told in ended if not told.error}
        assert states == {"draft"}
        assert await bench.rows("SELECT count(*) FROM sources WHERE enabled") == [(2,)]


async def test_two_stops_of_one_source_at_once(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.bench.ready(on=True)
        async with await bench.connection() as other, other.transaction():
            await other.execute("SELECT 1 FROM sources FOR UPDATE")
            first = asyncio.create_task(both.call("disable_source", source=source["id"]))
            await until_a_lock(bench.conn)
            second = await both.call("disable_source", source=source["id"])
            assert second.text == "rate_limited 1"
        assert not (await first).error
        assert not (await both.call("disable_source", source=source["id"])).error
