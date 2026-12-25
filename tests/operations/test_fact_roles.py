"""The check of the database roles over the console and the tool (``docs/work/M13-20.md`` criterion
2): the lines of the command, run as the owner, for each state of the rights. The console reads as
a login user of ``brain_console``, which is no member of anything else. Real PostgreSQL, synthetic
data."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.operations.database_grants_policy import Role
from tests.operations.console_support import ActiveConnections
from tests.operations.database_role_support import (
    Conn,
    RoleSet,
    acl,
    execute,
    granted_database,
    role_set,
)
from tests.operations.fact_support import Commands, ask, same
from tests.operations.mcp_support import Server, identities, serving
from tests.operations.onboard_support import Desk

pytestmark = pytest.mark.anyio
ODD = "t\nx\u202e\u00e9"


@pytest.fixture
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
def db_url(roles: RoleSet) -> Iterator[str]:
    """Instead of the plain one: the console's user can read here, and the desk is the owner."""
    with granted_database(roles) as url:
        yield url


class Watched(ActiveConnections):
    """After each read: what the connection says of itself, before it goes back to the pool."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.left: list[tuple[TransactionStatus, Any]] = []

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        async with super()._connect() as conn:
            before = await (await conn.execute("SHOW search_path")).fetchone()
            try:
                yield conn
            finally:
                idle = conn.info.transaction_status
                after = await (await conn.execute("SHOW search_path")).fetchone()
                self.left.append((idle, after == before))


@asynccontextmanager
async def console(url: str, roles: RoleSet) -> AsyncIterator[Server]:
    watched = Watched(roles.url(url, Role.CONSOLE))
    async with serving(url, connections=watched) as server:
        yield server
    assert set(watched.left) == {(TransactionStatus.IDLE, True)}


State = Callable[[Conn, RoleSet], None]


def statements(*queries: tuple[str, Sequence[str]]) -> State:
    """``queries``, each with the roles that are put into it."""

    def make(conn: Conn, roles: RoleSet) -> None:
        for query, names in queries:
            execute(conn, query, *(roles.role(name) for name in names))

    return make


def odd_object(conn: Conn, roles: RoleSet) -> None:
    execute(conn, "CREATE TABLE {} (id int)", ODD)
    execute(conn, "GRANT SELECT ON {} TO {}", ODD, roles.role(Role.API))


STATES: dict[str, tuple[State, str]] = {
    "nothing": (statements(), ""),
    "a superfluous right": (
        statements(("GRANT DELETE ON sources TO {}", ["api"])),
        "has DELETE on table public.sources",
    ),
    "a right of everybody": (
        statements(("GRANT SELECT ON sources TO PUBLIC", [])),
        "PUBLIC has SELECT on table public.sources",
    ),
    "a missing right": (
        statements(("REVOKE SELECT (title) ON assets FROM {}", ["api"])),
        "SELECT (title) on table assets",
    ),
    "a missing right of the console": (
        statements(("REVOKE SELECT ON sources FROM {}", ["worker"])),
        "SELECT on table sources",
    ),
    "an attribute": (statements(("ALTER ROLE {} CREATEDB", ["worker"])), "CREATEDB"),
    "an object without a row": (statements(("CREATE TABLE more ()", [])), "more"),
    "an object with an odd name": (odd_object, "t\\nx\\u202e\u00e9"),
}


@pytest.mark.parametrize("name", STATES)
async def test_the_lines_are_those_of_the_command(
    name: str, roles: RoleSet, db_url: str, desk: Desk, aconn: Any
) -> None:
    await identities(aconn)
    make, said = STATES[name]
    with psycopg.connect(db_url, autocommit=True) as admin:
        make(admin, roles)
        before = acl(admin)
        lines = await Commands(desk).roles(roles.prefix)
        async with console(db_url, roles) as server:
            found = await same(server, "check_database_roles", prefix=roles.prefix)
        assert found == {
            "prefix": roles.prefix,
            "differences": lines,
            "total": len(lines),
        }
        assert acl(admin) == before
    assert (lines == []) == (name == "nothing")
    assert any(said in line for line in lines) or not said
    assert all(line.isprintable() for line in lines)


async def test_a_role_that_is_missing_and_another_prefix(
    roles: RoleSet, db_url: str, desk: Desk, aconn: Any
) -> None:
    await identities(aconn)
    with psycopg.connect(db_url, autocommit=True) as admin:
        execute(admin, "DROP OWNED BY {}, {}", roles.user("purge"), roles.role("purge"))
        execute(admin, "DROP ROLE {}, {}", roles.user("purge"), roles.role("purge"))
    async with console(db_url, roles) as server:
        for prefix in (roles.prefix, "nobody_has_it", "brain"):
            found = await same(server, "check_database_roles", prefix=prefix)
            assert found["differences"] == await Commands(desk).roles(prefix)
            assert found["total"] == (1 if prefix == roles.prefix else 6)
        default = await same(server, "check_database_roles")
        assert default == found
        assert default["prefix"] == "brain"


async def test_an_older_server_is_refused(
    roles: RoleSet, db_url: str, aconn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await identities(aconn)
    async with console(db_url, roles) as server:
        monkeypatch.setattr(psycopg.ConnectionInfo, "server_version", 150009)
        found = await same(server, "check_database_roles", prefix=roles.prefix)
        assert found == {
            "error": {
                "code": "old_server",
                "field": None,
                "message": "The check needs PostgreSQL 16 or later.",
            }
        }
        assert (await ask(server, "check_database_roles")).status_code == 409
        monkeypatch.undo()
        assert (await ask(server, "check_database_roles")).status_code == 200


async def test_a_long_list_is_cut_and_says_so(
    roles: RoleSet, db_url: str, desk: Desk, aconn: Any
) -> None:
    await identities(aconn)
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(
            "DO $$ BEGIN FOR n IN 1..5000 LOOP "
            "EXECUTE format('CREATE SEQUENCE %I', 'without_a_row_' || repeat('x', 40) || n); "
            "END LOOP; END $$"
        )
    lines = await Commands(desk).roles(roles.prefix)
    assert len(lines) == 5000
    async with console(db_url, roles) as server:
        answer = await ask(server, "check_database_roles", f"prefix={roles.prefix}")
    found = answer.json()
    assert found["total"] == 5000 > len(found["differences"])
    assert found["differences"] == lines[: len(found["differences"])]
    assert 250 * 1024 < len(answer.content) <= 256 * 1024
