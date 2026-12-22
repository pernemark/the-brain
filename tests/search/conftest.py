from collections.abc import AsyncIterator

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.search.support import World


@pytest.fixture
async def world() -> AsyncIterator[World]:
    """A migrated database and an index alias of this test alone."""
    with temporary_database(services.database_url()) as url:
        found = World(url)
        try:
            yield found
        finally:
            await found.drop_indexes()
