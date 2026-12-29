"""The version of a reading identity (``docs/work/M12-85.md``, migration 0033): new after every
change of the row or of its two sets, whoever writes, and chosen by nobody. Real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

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
    "principals": lambda conn, _: si.set_principals(conn, NAME, []),
    "sources": lambda conn, _: si.set_sources(conn, NAME, []),
    "switched": lambda conn, _: si.set_enabled(conn, NAME, False),
    "upsert": lambda conn, _: si.upsert(conn, NAME),
    "principal_inserted": statement(
        b"INSERT INTO service_identity_principals VALUES ('agent-runner', 'fake:group/ops')"
    ),
    "principal_updated": statement(
        b"UPDATE service_identity_principals SET principal = 'fake:group/ops'"
    ),
    "principal_deleted": statement(b"DELETE FROM service_identity_principals"),
    "principals_truncated": statement(b"TRUNCATE service_identity_principals"),
    "sources_truncated": statement(b"TRUNCATE service_identity_sources"),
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


async def version(conn: AConn) -> str:
    found = await held(conn, NAME)
    assert found is not None
    return found.version


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
async def test_every_change_gives_a_new_version(
    database: tuple[AConn, str, str], change: Change
) -> None:
    owner = database[0]
    source = await filled(owner)
    old = await version(owner)
    await change(owner, source)
    new = await version(owner)
    assert (new != old, len(new), set(new) <= set("0123456789abcdef")) == (True, 64, True)


async def test_no_role_chooses_it_and_none_needs_a_right_on_it(
    database: tuple[AConn, str, str],
) -> None:
    owner, console, operator = database
    await filled(owner)
    chosen = "a" * 64
    await owner.execute("UPDATE service_identities SET version = %s", (chosen,))
    assert await version(owner) != chosen
    for url in (console, operator):
        async with await AConn.connect(url, autocommit=True) as conn:
            old = await version(owner)
            await si.set_principals(conn, NAME, [])
            await si.set_principals(conn, NAME, [ENG])
            assert await version(owner) != old
