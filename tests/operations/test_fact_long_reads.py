"""What the six routes cost, as counts, and the long reads (``docs/work/M13-20.md`` criteria 7 and
8). Waiting is made with a lock that the test holds. Real PostgreSQL, synthetic data."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.catalog import gap_counts
from brain.operations.database_grants_policy import Role
from brain.operations.operator_access import MCP_NAME
from tests.operations.console_support import LIST, UNKNOWN, ActiveConnections, add
from tests.operations.console_write_support import until
from tests.operations.database_role_support import execute, granted_database, role_set
from tests.operations.fact_support import ROUTES, Catalog, ask, written
from tests.operations.mcp_support import Server, identities, serving
from tests.operations.support import UNAVAILABLE_BODY, AConn
from tests.operations.test_fact_pages import STALLS, fill
from tests.operations.test_fact_refused import Statements, refusal

pytestmark = pytest.mark.anyio
OF_THE_CHECK = 4  # the snapshot's three, and the operator's identity
LONG = "timeout_seconds=60"


async def statements(server: Server, watched: Statements, tool: str, **asked: Any) -> list[str]:
    """What a good answer sent, without what every read sends."""
    watched.sent.clear()
    answer = await ask(server, tool, written(asked))
    assert answer.status_code == 200, answer.text
    return watched.sent[OF_THE_CHECK:]


# --- criterion 7 ----------------------------------------------------------------------------------


async def test_the_statements_of_the_gaps(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    watched = Statements(db_url)
    ids = {number: await add(aconn, f"with {number}") for number in (10, 1000)}
    for number, source in ids.items():
        await fill(aconn, source, number)
    async with serving(db_url, connections=watched) as server:
        few, many = [
            await statements(server, watched, "list_gaps", source=source, limit=500)
            for source in ids.values()
        ]
        assert few == many
        for sent in few:
            assert "config" not in sent
        reading = [each for each in few if "coverage_counts" in each]
        assert len(reading) == 1

        for number in range(60):
            await fill(aconn, await add(aconn, f"more {number}"), 1)
        first = await statements(server, watched, "list_gaps", limit=1)
        assert len([each for each in first if "coverage_counts" in each]) == 2
        assert len(first) == 2 * len(few) - 1  # the sources are listed once
        assert not [each for each in first if "config" in each]


async def test_the_statements_of_the_others(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    watched = Statements(db_url)
    source = await add(aconn, "wiki")
    await fill(aconn, source, 30)
    await aconn.execute(STALLS.encode(), {"s": source})
    async with serving(db_url, connections=watched) as server:
        for limit in (1, 500):
            assert len(await statements(server, watched, "list_stalls", limit=limit)) == 1
            of_one = await statements(server, watched, "list_stalls", source=source, limit=limit)
            assert len(of_one) == 2
            listed = await statements(
                server, watched, "list_collections", source=source, limit=limit
            )
            assert len(listed) == 3
        asked = {"source": source, "collection": "c1"}
        assert len(await statements(server, watched, "get_collection", **asked)) == 2
        assert not [each for each in watched.sent if "config" in each]


async def test_the_statements_of_the_role_check(aconn: AConn) -> None:
    """A fixed number, and one for each right that is not expected: it asks for its name."""
    del aconn
    with role_set() as roles, granted_database(roles) as url:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            await identities(conn)
        watched = Statements(roles.url(url, Role.CONSOLE))
        async with serving(url, connections=watched) as server:
            asked = {"prefix": roles.prefix}
            clean = await statements(server, watched, "check_database_roles", **asked)
            with psycopg.connect(url, autocommit=True) as admin:
                for number, table in enumerate(("sources", "jobs", "assets"), 1):
                    execute(admin, f"GRANT DELETE ON {table} TO {{}}", roles.role(Role.API))
                    sent = await statements(server, watched, "check_database_roles", **asked)
                    assert len(sent) == len(clean) + number


async def test_each_call_has_one_connection_and_gives_it_back(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    source = str(await add(aconn, "wiki"))
    await Catalog(aconn).collection(UUID(source), "A")
    good = {
        "list_gaps": {},
        "list_collections": {"source": source},
        "get_collection": {"source": source, "collection": "A"},
        "get_operator": {"name": MCP_NAME},
        "check_database_roles": {},
        "list_stalls": {},
    }
    async with serving(db_url, operator_timeout_seconds=1) as server:
        given = server.connections

        async def used(tool: str, query: str) -> int:
            before = given.borrows
            status = (await ask(server, tool, query)).status_code
            assert (given.borrows, given.active) == (before + 1, 0), (tool, query)
            return status

        for tool, asked in good.items():
            assert await used(tool, written(asked)) == 200
            assert await used(tool, "x=y") == 422
        for tool in ("list_gaps", "list_collections", "list_stalls"):
            assert await used(tool, f"source={UNKNOWN}") == 404
        async with aconn.transaction():
            await aconn.execute("LOCK TABLE collections, sources IN ACCESS EXCLUSIVE MODE")
            assert await used("list_collections", written(good["list_collections"])) == 503
            before = given.borrows
            leaving = asyncio.create_task(ask(server, "list_gaps", ""))
            await until(lambda: given.active == 1)
            leaving.cancel()
            await asyncio.gather(leaving, return_exceptions=True)
            assert (given.borrows, given.active) == (before + 1, 0)
        assert await used("list_gaps", "") == 200


# --- criterion 8 ----------------------------------------------------------------------------------


@asynccontextmanager
async def held(server: Server, conn: AConn) -> AsyncIterator[asyncio.Task[Any]]:
    """A long read of one source that waits for a table until the end of the block."""
    active = server.connections.active
    async with conn.transaction():
        await conn.execute("LOCK TABLE coverage_items IN ACCESS EXCLUSIVE MODE")
        task = asyncio.create_task(ask(server, "list_gaps", LONG))
        await until(lambda: server.connections.active == active + 1)
        yield task


@pytest.fixture
async def catalog(aconn: AConn) -> AConn:
    await identities(aconn)
    await fill(aconn, await add(aconn, "wiki"), 3)
    return aconn


class Waiting(ActiveConnections):
    """Notes the bound that the server has for each statement of a read."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.bounds: list[str] = []

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        async with super()._connect() as conn:
            yield _Bound(conn, self.bounds)


class _Bound:
    def __init__(self, inner: AConn, bounds: list[str]) -> None:
        self._inner = inner
        self._bounds = bounds

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if b"statement_timeout = " in (query if isinstance(query, bytes) else b""):
            self._bounds.append(query.decode().rpartition(" ")[2])
        return await self._inner.execute(query, params)


async def test_the_bound_of_one_read(db_url: str, catalog: AConn) -> None:
    del catalog
    connections = Waiting(db_url)
    async with serving(db_url, connections=connections, operator_timeout_seconds=7) as server:
        for query in ("", "timeout_seconds=1", "timeout_seconds=7", "timeout_seconds=120", ""):
            assert (await ask(server, "list_gaps", query)).status_code == 200
        assert connections.bounds == ["7000", "1000", "7000", "120000", "7000"]


async def test_one_long_read_at_a_time(db_url: str, catalog: AConn) -> None:
    async with serving(db_url, operator_timeout_seconds=10) as server:
        async with held(server, catalog) as task:
            borrowed = server.connections.borrows
            for _ in range(3):
                answer = await ask(server, "list_gaps", LONG)
                assert (answer.status_code, answer.json()) == (409, refusal("busy", None))
            told = await server.call("list_gaps", {"timeout_seconds": 11})
            assert told.error
            assert told.text == answer.text
            assert server.connections.borrows == borrowed
            # At the bound of the setting it is no long read, and the page works.
            assert (await ask(server, "list_stalls", "")).status_code == 200
            assert (await server.console.get(LIST)).status_code == 200
            short = asyncio.create_task(ask(server, "list_gaps", "timeout_seconds=10"))
            await until(lambda: server.connections.active == 2)
        assert (await task).status_code == 200
        assert (await short).status_code == 200
        assert (await ask(server, "list_gaps", LONG)).status_code == 200


async def test_a_short_one_answers_beside_a_long_one(db_url: str, catalog: AConn) -> None:
    del catalog
    async with serving(db_url, operator_timeout_seconds=10) as server:
        gate = asyncio.Event()
        waits: list[str] = []
        real = gap_counts.read

        async def read(conn: Any, source_id: UUID) -> Any:
            if not waits:
                waits.append("long")
                await gate.wait()
            return await real(conn, source_id)

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(gap_counts, "read", read)
            task = asyncio.create_task(ask(server, "list_gaps", LONG))
            await until(lambda: bool(waits))
            assert (await ask(server, "list_gaps", "")).status_code == 200
            assert (await ask(server, "list_gaps", LONG)).status_code == 409
            gate.set()
            assert (await task).status_code == 200


async def test_the_next_long_read_is_let_in_after_each_end(db_url: str, catalog: AConn) -> None:
    async with serving(db_url, operator_timeout_seconds=1) as server:
        async with held(server, catalog) as task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert task.cancelled()
            assert server.connections.active == 0
            answer = await ask(server, "list_gaps", "timeout_seconds=2")  # it runs out of time
            assert (answer.status_code, answer.content) == (503, UNAVAILABLE_BODY)
            told = await server.call("list_gaps", {"timeout_seconds": 2})
            assert (told.text, told.error) == ("unavailable", True)
        for query in (f"{LONG}&source={UNKNOWN}", LONG, f"{LONG}&after=x", LONG):
            assert (await ask(server, "list_gaps", query)).status_code in (200, 404, 422)
        assert (await ask(server, "list_gaps", LONG)).status_code == 200
        assert (await ask(server, "list_gaps", LONG, "wrong")).status_code == 401
        nobody = server.console.token(name="nobody")
        assert (await ask(server, "list_gaps", LONG, nobody)).status_code == 403
        assert (await ask(server, "list_gaps", LONG)).status_code == 200


async def test_a_statement_over_the_bound_is_the_503(db_url: str, catalog: AConn) -> None:
    async with serving(db_url, operator_timeout_seconds=1) as server:
        async with catalog.transaction():
            await catalog.execute(
                "LOCK TABLE sources, collections, extraction_stalls, service_identity_principals "
                "IN ACCESS EXCLUSIVE MODE"
            )
            asked = {
                "list_gaps": "",
                "list_collections": f"source={UNKNOWN}",
                "get_collection": f"source={UNKNOWN}&collection=A",
                "get_operator": f"name={MCP_NAME}",
                "list_stalls": "",
            }
            answers = await asyncio.gather(
                *(ask(server, tool, query) for tool, query in asked.items())
            )
            for answer in answers:
                assert (answer.status_code, answer.content) == (503, UNAVAILABLE_BODY)
        assert server.connections.active == 0
        assert set(asked) | {"check_database_roles"} == set(ROUTES)
