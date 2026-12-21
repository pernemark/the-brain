from collections.abc import AsyncIterator
from uuid import UUID

import psycopg
import pytest

from tests.relationships.support import AConn, new_source


@pytest.fixture
async def aconn(migrated_database_url: str) -> AsyncIterator[AConn]:
    """An autocommit connection: each store call is its own transaction."""
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


@pytest.fixture
async def source_id(aconn: AConn) -> UUID:
    return await new_source(aconn)
