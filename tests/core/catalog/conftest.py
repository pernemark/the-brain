from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import sources
from brain.testing import services
from brain.testing.postgres import temporary_database

AConn = psycopg.AsyncConnection[Any]


@pytest.fixture
async def aconn(migrated_database_url: str) -> AsyncIterator[AConn]:
    """An autocommit connection to the migrated database, so each catalog call is its own
    transaction. Tests isolate themselves by creating their own source."""
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


@pytest.fixture
async def source_id(aconn: AConn) -> UUID:
    created = await sources.upsert(aconn, name=f"source-{uuid4()}", connector_type="fake")
    return created.id


@pytest.fixture
def own_database_url() -> Iterator[str]:
    """A migrated database of the test's own, for tests that add triggers or other DDL."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def connect(migrated_database_url: str) -> AsyncIterator[Callable[[], Awaitable[AConn]]]:
    """Open more autocommit connections (for concurrency tests); all are closed afterwards."""
    opened: list[AConn] = []

    async def open_one() -> AConn:
        conn = await psycopg.AsyncConnection.connect(migrated_database_url, autocommit=True)
        opened.append(conn)
        return conn

    yield open_one
    for conn in opened:
        await conn.close()
