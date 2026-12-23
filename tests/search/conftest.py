import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.search.code_support import CodeWorld, real_world
from tests.search.combined_support import Both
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


@pytest.fixture
async def code() -> AsyncIterator[CodeWorld]:
    """A migrated database, real mirrors, and a spool of this test that no indexer reads."""
    with (
        temporary_database(services.database_url()) as url,
        tempfile.TemporaryDirectory(prefix="code-") as name,
    ):
        yield CodeWorld(url, Path(name))


@pytest.fixture
async def zoekt() -> AsyncIterator[CodeWorld]:
    """The same on the spool of the real indexer."""
    with (
        temporary_database(services.database_url()) as url,
        tempfile.TemporaryDirectory(prefix="code-") as name,
    ):
        async with real_world(url, Path(name)) as found:
            yield found


@pytest.fixture
async def both(world: World, zoekt: CodeWorld) -> Both:
    """One catalog for documents and code, on the real OpenSearch and Zoekt."""
    zoekt.connect = world.connect
    return Both(world, zoekt)
