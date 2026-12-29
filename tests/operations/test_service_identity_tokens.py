"""The digest of a reading identity and the row tokens it is made from (``docs/work/M12-85.md``,
migration 0033): another one after every write of a set, whoever writes, and no role chooses a
token. Real PostgreSQL, synthetic data."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import service_identities as si
from brain.core.service_identity_held import held
from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.support import AConn
from tests.operations.unconfirmed_support import insert as insert_source

pytestmark = pytest.mark.anyio

NAME = "agent-runner"
ENG = "fake:group/eng"
Change = Callable[[AConn, UUID], Awaitable[Any]]


def statement(text: bytes) -> Change:
    async def run(conn: AConn, _: UUID) -> Any:
        await conn.execute(text)

    return run


CHANGES: dict[str, Change] = {
    "principals_emptied": lambda conn, _: si.set_principals(conn, NAME, []),
    "principals_written_again": lambda conn, _: si.set_principals(conn, NAME, [ENG]),
    "sources_emptied": lambda conn, _: si.set_sources(conn, NAME, []),
    "sources_written_again": lambda conn, source: si.set_sources(conn, NAME, [source]),
    "principal_inserted": statement(
        b"INSERT INTO service_identity_principals (name, principal) "
        b"VALUES ('agent-runner', 'fake:group/ops')"
    ),
    "principal_updated": statement(
        b"UPDATE service_identity_principals SET principal = 'fake:group/ops'"
    ),
    "source_updated": statement(b"UPDATE service_identity_sources SET source_id = source_id"),
    "principal_deleted": statement(b"DELETE FROM service_identity_principals"),
    "source_gone": lambda conn, source: conn.execute(
        "DELETE FROM sources WHERE id = %s", (source,)
    ),
}


@pytest.fixture
async def database() -> AsyncIterator[tuple[AConn, str, str]]:
    """The owner's connection, and the URL of the database as the console and as the operator."""
    with role_set() as roles, granted_database(roles) as url:
        console, operator = (roles.url(url, role) for role in (Role.CONSOLE, Role.OPERATOR))
        async with await AConn.connect(url, autocommit=True) as owner:
            yield owner, console, operator


async def filled(owner: AConn) -> UUID:
    source = await insert_source(owner, "wiki", "fake", {}, enabled=True)
    await si.upsert(owner, NAME)
    await si.set_principals(owner, NAME, [ENG])
    await si.set_sources(owner, NAME, [source])
    return source


async def digest(conn: AConn) -> str:
    found = await held(conn, NAME)
    assert found is not None
    return found.digest


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
async def test_every_write_of_a_set_gives_another_digest(
    database: tuple[AConn, str, str], change: Change
) -> None:
    owner = database[0]
    source = await filled(owner)
    old = await digest(owner)
    await change(owner, source)
    new = await digest(owner)
    assert (new != old, len(new), set(new) <= set("0123456789abcdef")) == (True, 64, True)


async def test_no_role_chooses_a_token_and_those_that_write_a_set_renew_the_digest(
    database: tuple[AConn, str, str],
) -> None:
    owner, console, operator = database
    await filled(owner)
    for url in (console, operator):
        async with await AConn.connect(url, autocommit=True) as conn:
            for text in (
                "INSERT INTO service_identity_principals (name, principal, token) "
                "VALUES ('agent-runner', 'fake:group/ops', gen_random_uuid())",
                "UPDATE service_identity_principals SET token = gen_random_uuid()",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    await conn.execute(text.encode())
            old = await digest(conn)
            await si.set_principals(conn, NAME, [ENG])
            assert await digest(conn) != old
