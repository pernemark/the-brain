from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest


@pytest.fixture
async def aconn(migrated_database_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """An autocommit connection to the shared migrated database. Tests isolate themselves by
    creating their own sources and assets, and assert only on ids they created."""
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn
