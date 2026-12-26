"""A client that leaves, and a statement that was lost (``docs/work/M13-20.md``, the amendment of
2026-12-25): the places are free when the statement has ended in the server, not before. By ASGI
against the real app and real PostgreSQL; waiting is made with a lock that the test holds."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
import psycopg
import pytest
from starlette.types import Message

from brain.core import own_task
from brain.core.catalog import gap_counts
from brain.operations import mcp_edge, mcp_limits
from brain.operations.operator_access import CONSOLE
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection
from brain.testing.fake_identity import FakeAuthenticator
from tests.mcp.support import message, protocol_headers
from tests.operations.console_support import LIST, add
from tests.operations.fact_support import ROUTES, ask
from tests.operations.mcp_support import CLIENT, Server, identities, serving
from tests.operations.support import HOUR, OPERATOR, UNAVAILABLE_BODY, AConn, settings
from tests.operations.test_fact_pages import fill

pytestmark = pytest.mark.anyio
RUNNING = (
    b"SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
    b"AND state = 'active' AND query ~ 'coverage_items|pg_sleep' AND query NOT LIKE '%pg_stat%' "
    b"AND query NOT LIKE 'LOCK%'"
)
LONG = {"timeout_seconds": 60}


class Leaver:
    """One tool call of the newest protocol version, whose client leaves at :meth:`leave`."""

    def __init__(self, server: Server, arguments: dict[str, Any], tool: str = "list_gaps") -> None:
        self._server = server
        self._body = json.dumps(
            message("tools/call", {"name": tool, "arguments": arguments})
        ).encode()
        self._headers = [*protocol_headers("tools/call", tool), *server.bearer()]
        self._gone = asyncio.Event()
        self._asked = False
        self.task = asyncio.create_task(self._ask())

    async def _receive(self) -> Message:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _ask(self) -> None:
        async def send(told: Message) -> None:
            pass

        scope = {
            **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1"},
            **{"method": "POST", "scheme": "http", "path": "/mcp", "raw_path": b"/mcp"},
            **{"query_string": b"", "root_path": "", "client": CLIENT, "server": ("test", 80)},
            "headers": [(key.lower().encode(), value.encode()) for key, value in self._headers],
        }
        await self._server.app(scope, self._receive, send)

    def leave(self) -> None:
        self._gone.set()


class Database:
    """What the test sees of the server, over two connections of its own."""

    def __init__(self, locks: AConn, sees: AConn) -> None:
        self._locks = locks
        self._sees = sees

    @asynccontextmanager
    async def locked(self) -> AsyncIterator[None]:
        async with self._locks.transaction():
            await self._locks.execute("LOCK TABLE coverage_items IN ACCESS EXCLUSIVE MODE")
            yield

    async def running(self) -> int:
        row = await (await self._sees.execute(RUNNING)).fetchone()
        assert row is not None
        return int(row[0])

    async def comes_to(self, number: int, seconds: float = 15) -> None:
        async with asyncio.timeout(seconds):
            while await self.running() != number:
                await asyncio.sleep(0.02)


@pytest.fixture
async def database(db_url: str, aconn: AConn) -> AsyncIterator[Database]:
    await identities(aconn)
    await fill(aconn, await add(aconn, "wiki"), 3)
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as sees:
        yield Database(aconn, sees)


Cancel = Callable[..., Awaitable[None]]


@pytest.fixture
def cancels(monkeypatch: pytest.MonkeyPatch) -> Callable[[Cancel], None]:
    """Puts something in the place of psycopg's cancel request."""

    def put(instead: Cancel) -> None:
        monkeypatch.setattr(psycopg.AsyncConnection, "_try_cancel", instead)

    return put


async def lose(conn: Any, **_: Any) -> None:
    """The request does not reach the server, and psycopg gives the connection up."""
    conn.pgconn.finish()


async def refused_long(server: Server) -> None:
    told = await server.call("list_gaps", LONG)
    assert (json.loads(told.text)["error"]["code"], told.error) == ("busy", True)
    assert (await ask(server, "list_gaps", "timeout_seconds=60")).status_code == 409


@asynccontextmanager
async def waiting(server: Server, database: Database) -> AsyncIterator[None]:
    """A long read is let in: its statement waits in the server."""
    task = asyncio.create_task(ask(server, "list_gaps", "timeout_seconds=60"))
    await database.comes_to(1)
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# --- a client that leaves -------------------------------------------------------------------------


async def test_the_statement_has_ended_when_the_call_has(db_url: str, database: Database) -> None:
    async with serving(db_url, operator_timeout_seconds=10) as server, database.locked():
        for asked in (LONG, {}, LONG):
            leaver = Leaver(server, asked)
            await database.comes_to(1)
            leaver.leave()
            async with asyncio.timeout(4):
                await leaver.task
            assert await database.running() == 0
            assert server.connections.active == 0
        async with waiting(server, database):
            pass


async def test_until_then_every_place_is_taken(
    db_url: str,
    database: Database,
    cancels: Callable[[Cancel], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server's word on the cancel request is held back: the long read's place, the one among
    the calls at once and the one at the edge are taken until the statement has ended."""
    gate, asked = asyncio.Event(), asyncio.Event()
    real = psycopg.AsyncConnection._try_cancel

    async def held(conn: Any, **more: Any) -> None:
        asked.set()
        await gate.wait()
        await real(conn, **more)

    cancels(held)
    monkeypatch.setattr(own_task, "LEFT", 1e6)  # the server's word ends the wait, not the time
    async with serving(db_url, operator_timeout_seconds=59) as server, database.locked():
        leaver = Leaver(server, LONG)
        await database.comes_to(1)
        leaver.leave()
        await asked.wait()
        assert (await ask(server, "list_gaps", "timeout_seconds=60")).status_code == 409
        # A second one of a client waits behind it for its turn, which is not free either.
        before = len(server.asked)
        second = asyncio.create_task(server.call("list_gaps", LONG))
        async with asyncio.timeout(2):  # and the waiting leaves the process its time
            assert not (await server.call("list_sources")).error
            assert (await server.console.get(LIST)).status_code == 200
        with monkeypatch.context() as patched:
            patched.setattr(mcp_limits, "AT_ONCE", 1)
            assert (await server.call("list_sources")).text == "rate_limited 1"
        with monkeypatch.context() as patched:
            patched.setattr(mcp_edge, "AT_ONCE", 1)
            assert (await server.raw_call("list_sources")).status_code == 503
        assert (await database.running(), server.connections.active) == (1, 1)
        assert not leaver.task.done()
        assert not second.done()
        assert "/api/gaps" not in [each.path for each in server.asked[before:]]
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        gate.set()
        await leaver.task
        assert (await database.running(), server.connections.active) == (0, 0)
        monkeypatch.setattr(mcp_limits, "AT_ONCE", 1)
        monkeypatch.setattr(mcp_edge, "AT_ONCE", 1)
        assert not (await server.call("list_sources")).error
        async with waiting(server, database):
            pass


async def test_a_caller_that_is_cancelled_twice_waits_all_the_same(
    db_url: str, database: Database, cancels: Callable[[Cancel], None]
) -> None:
    gate, asked = asyncio.Event(), asyncio.Event()
    real = psycopg.AsyncConnection._try_cancel

    async def held(conn: Any, **more: Any) -> None:
        asked.set()
        await gate.wait()
        await real(conn, **more)

    cancels(held)
    async with serving(db_url, operator_timeout_seconds=10) as server, database.locked():
        task = asyncio.create_task(ask(server, "list_gaps", "timeout_seconds=60"))
        await database.comes_to(1)
        task.cancel()
        await asked.wait()
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0.05)
        await refused_long(server)
        assert await database.running() == 1
        gate.set()
        await asyncio.gather(task, return_exceptions=True)
        assert await database.running() == 0
        async with waiting(server, database):
            pass


async def test_the_pool_closes_after_what_was_cancelled(
    db_url: str, database: Database, cancels: Callable[[Cancel], None]
) -> None:
    asked = asyncio.Event()
    real = psycopg.AsyncConnection._try_cancel

    async def slow(conn: Any, **more: Any) -> None:
        asked.set()
        await asyncio.sleep(0.3)
        await real(conn, **more)

    cancels(slow)
    async with database.locked():
        async with serving(db_url, operator_timeout_seconds=10) as server:
            task = asyncio.create_task(ask(server, "list_gaps", "timeout_seconds=60"))
            await database.comes_to(1)
            task.cancel()
            await asked.wait()
        assert (await database.running(), server.connections.active) == (0, 0)
        await asyncio.gather(task, return_exceptions=True)


# --- a statement that was lost --------------------------------------------------------------------


async def test_a_lost_long_read_keeps_its_places_until_it_has_ended(
    db_url: str,
    database: Database,
    cancels: Callable[[Cancel], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancels(lose)
    async with serving(db_url, operator_timeout_seconds=1) as server, database.locked():
        leaver = Leaver(server, {"timeout_seconds": 3})
        await database.comes_to(1)
        leaver.leave()
        async with asyncio.timeout(2):  # nothing waits for it
            await leaver.task
        assert await database.running() == 1
        await refused_long(server)
        with monkeypatch.context() as patched:
            patched.setattr(mcp_limits, "AT_ONCE", 1)
            assert (await server.call("list_sources")).text == "rate_limited 1"
            assert (await server.console.get(LIST)).status_code == 200
        assert not (await server.call("list_sources")).error
        while await database.running():
            await refused_long(server)
            await asyncio.sleep(0.1)


async def test_a_lost_short_read_keeps_no_long_one_out(
    db_url: str, database: Database, cancels: Callable[[Cancel], None]
) -> None:
    cancels(lose)
    async with serving(db_url, operator_timeout_seconds=10) as server, database.locked():
        leaver = Leaver(server, {})
        await database.comes_to(1)
        leaver.leave()
        await leaver.task
        assert await database.running() == 1
        long = asyncio.create_task(ask(server, "list_gaps", "timeout_seconds=60"))
        await database.comes_to(2)
        long.cancel()
        await asyncio.gather(long, return_exceptions=True)


async def test_a_lost_one_counts_no_longer_than_its_bound(db_url: str, database: Database) -> None:
    async with serving(db_url, operator_timeout_seconds=1) as server:
        async with database.locked():
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(psycopg.AsyncConnection, "_try_cancel", lose)
                leaver = Leaver(server, {"timeout_seconds": 3})
                await database.comes_to(1)
                leaver.leave()
                await leaver.task
            await refused_long(server)
        async with asyncio.timeout(3 + own_task.MARGIN + 1):
            while (await ask(server, "list_gaps", "timeout_seconds=2")).status_code == 409:
                await asyncio.sleep(0.05)


@pytest.mark.parametrize("mode", ["2026-07-28", "2025-11-25"])
async def test_a_read_that_met_its_bound_is_lost_too(
    db_url: str, database: Database, cancels: Callable[[Cancel], None], mode: str
) -> None:
    """Nobody leaves: the bound of the read cancels again while psycopg waits for the server."""

    async def never(conn: Any, **_: Any) -> None:
        await asyncio.sleep(60)

    cancels(never)
    async with serving(db_url, operator_timeout_seconds=1) as server:
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(gap_counts, "read", _asleep)
            told = await server.call("list_gaps", {"timeout_seconds": 2}, mode=mode)
            assert (told.text, told.error) == ("unavailable", True)
        assert await database.running() == 1
        assert (await ask(server, "list_gaps", "")).status_code == 200
        while await database.running():
            await refused_long(server)
            await asyncio.sleep(0.1)


async def _asleep(conn: Any, source_id: Any) -> None:
    """Its statement begins as late as it can: it ends a whole bound after the read's."""
    await conn.execute("SET LOCAL statement_timeout = 6000")
    await conn.execute("SELECT pg_sleep(5)")


async def test_one_of_the_page_takes_no_place_of_the_tools(
    db_url: str,
    database: Database,
    cancels: Callable[[Cancel], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancels(lose)
    monkeypatch.setattr(mcp_limits, "AT_ONCE", 1)
    async with serving(db_url, operator_timeout_seconds=1) as server, database.locked():
        page = asyncio.create_task(server.console.get(f"{ROUTES['list_gaps']}?timeout_seconds=3"))
        await database.comes_to(1)
        page.cancel()
        await asyncio.gather(page, return_exceptions=True)
        assert await database.running() == 1
        assert not (await server.call("list_sources")).error
        await refused_long(server)  # there is one long read for both doors


async def test_a_server_that_does_not_answer_holds_the_call_for_a_while_only(
    db_url: str,
    database: Database,
    cancels: Callable[[Cancel], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(conn: Any, **_: Any) -> None:
        await asyncio.sleep(60)

    cancels(never)
    monkeypatch.setattr(own_task, "LEFT", 0.5)
    monkeypatch.setattr(own_task, "STEP", 0.1)
    async with serving(db_url, operator_timeout_seconds=10) as server, database.locked():
        leaver = Leaver(server, LONG)
        await database.comes_to(1)
        leaver.leave()
        async with asyncio.timeout(4):
            await leaver.task
        await refused_long(server)


# --- a write, and the bound of a whole read -------------------------------------------------------


async def test_a_write_whose_caller_leaves_stores_nothing_and_holds_no_lock(
    db_url: str, aconn: AConn
) -> None:
    await identities(aconn)
    source = await add(aconn, "wiki")
    fake = FakeAuthenticator()

    @asynccontextmanager
    async def connections() -> AsyncIterator[Connection]:
        async with await psycopg.AsyncConnection.connect(db_url) as conn:
            yield conn

    made = settings(operator_identities=[OPERATOR], operator_timeout_seconds=30)
    reads = OperatorReads(made, fake, connections)
    token = f"Bearer {fake.issue('service', OPERATOR, HOUR)}"
    caller = await reads.authenticate([token], CONSOLE)
    changed = asyncio.Event()
    told: list[str] = []

    async def action(conn: Connection) -> None:
        await conn.execute("UPDATE sources SET name = 'other' WHERE id = %s", (source,))
        changed.set()
        await conn.execute("SELECT pg_sleep(60)")

    async def leaves(scope: anyio.CancelScope) -> None:
        await changed.wait()
        await asyncio.sleep(0.1)
        scope.cancel()

    async with anyio.create_task_group() as group:
        group.start_soon(leaves, group.cancel_scope)
        await reads.write(caller, action, reads.budget(), told.append)
    assert told == ["CancelledError"]
    query = b"SELECT name FROM sources WHERE id = %s FOR UPDATE NOWAIT"
    assert await (await aconn.execute(query, (source,))).fetchone() == ("wiki",)


async def test_the_bound_is_that_of_the_whole_read(
    db_url: str, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Waiting outside every statement, where ``statement_timeout`` does not reach."""
    real = gap_counts.read
    seconds = 0.0

    async def read(conn: Any, source_id: Any) -> Any:
        await asyncio.sleep(seconds)
        return await real(conn, source_id)

    monkeypatch.setattr(gap_counts, "read", read)
    seconds = 1.5
    async with serving(db_url, operator_timeout_seconds=1) as server:
        assert (await ask(server, "list_gaps", "timeout_seconds=60")).status_code == 200
        assert (await ask(server, "list_gaps", "")).status_code == 503
    seconds = 5.0
    async with serving(db_url, operator_timeout_seconds=10) as server:
        async with asyncio.timeout(4):
            answer = await ask(server, "list_gaps", "timeout_seconds=1")
        assert (answer.status_code, answer.content) == (503, UNAVAILABLE_BODY)
