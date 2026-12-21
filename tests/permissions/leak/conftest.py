"""Fixtures of the leak suite: a migrated database of this module's own, the corpus, a connection.

The database comes from ``brain.testing.postgres.temporary_database`` with the URL of
``brain.testing.services.database_url()`` (standing rule 1): without ``BRAIN_TEST_DATABASE_URL``
the suite skips locally and fails in CI.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.permissions.leak.corpus import Corpus, build
from tests.permissions.leak.harness import AConn, connect


@pytest.fixture(scope="module")
def leak_url() -> Iterator[str]:
    """A migrated database for one test module, apart from every other test module."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def corpus(leak_url: str) -> AsyncIterator[Corpus]:
    """A fresh corpus (two sources of their own) for each test."""
    async with build(leak_url) as made:
        yield made


@pytest.fixture
async def conn(leak_url: str) -> AsyncIterator[AConn]:
    async with connect(leak_url) as opened:
        yield opened
