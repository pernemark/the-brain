from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg
import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.permissions.leak.corpus import Corpus, build


@pytest.fixture
def db_url() -> Iterator[str]:
    """A fresh migrated database of the test's own, so the test knows every source in it."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def aconn(db_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """An autocommit connection to the test's own database, for setting up rows."""
    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module")
def corpus_url() -> Iterator[str]:
    """A migrated database for one test module, for the synthetic leak corpus."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def corpus(corpus_url: str) -> AsyncIterator[Corpus]:
    """A fresh synthetic leak corpus (``tests/permissions/leak/corpus.py``, reused unchanged)."""
    async with build(corpus_url) as made:
        yield made


@pytest.fixture
async def corpus_conn(corpus_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """An autocommit connection to the corpus database, for changes made between requests."""
    async with await psycopg.AsyncConnection.connect(corpus_url, autocommit=True) as conn:
        yield conn
