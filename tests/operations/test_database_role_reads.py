"""The reads of the database roles over a blocking connection (M13-20 decision 7): one that waits
nowhere, so the command needs no event loop and works where one runs. Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import psycopg
import pytest

from brain.operations import database_role_reads as reads
from brain.operations import database_roles
from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import Conn


@pytest.fixture
def conn(db_url: str) -> Iterator[Conn]:
    with psycopg.connect(db_url) as opened:
        yield opened


def test_a_read_has_ended_when_the_call_returns(conn: Conn) -> None:
    assert reads.blocking(conn, reads.database) == conn.info.dbname


@pytest.mark.anyio
async def test_a_running_event_loop_is_not_in_its_way(conn: Conn) -> None:
    before = conn.execute("SHOW search_path").fetchone()
    found = database_roles.check(conn, "nobody_has_this")
    assert found == [f"the role nobody_has_this_{role} does not exist" for role in Role]
    assert conn.execute("SHOW search_path").fetchone() == before


def test_what_a_read_raises_comes_out(conn: Conn) -> None:
    async def fails(on: reads.Reader) -> None:
        await on.rows(b"SELECT 1 / 0")

    with pytest.raises(psycopg.errors.DivisionByZero):
        reads.blocking(conn, fails)


def test_a_read_that_waits_is_an_error(conn: Conn) -> None:
    ended = []

    async def waits(on: reads.Reader) -> None:
        try:
            await asyncio.sleep(0)
        finally:
            ended.append(on.server_version)

    with pytest.raises(RuntimeError, match="waited"):
        reads.blocking(conn, waits)
    assert ended == [conn.info.server_version]


def test_a_statement_without_a_result_has_no_rows(conn: Conn) -> None:
    async def sets(on: reads.Reader) -> reads.Rows:
        return await on.rows(b"SET LOCAL work_mem = '5MB'")

    assert reads.blocking(conn, sets) == []


def test_a_line_shows_what_is_not_printable() -> None:
    assert database_roles.printable("a\nb\u202ec é") == "a\\nb\\u202ec é"
