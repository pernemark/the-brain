from collections.abc import Iterator

import psycopg
import pytest

from brain.testing import netguard, services
from brain.testing.postgres import rolled_back_connection, temporary_database

# The guard is installed before any test module is imported or any test runs.
netguard.install()


def pytest_runtest_setup(item: pytest.Item) -> None:
    """A test run without the network guard fails, whatever the test does."""
    del item
    netguard.assert_installed()


@pytest.fixture
def anyio_backend() -> str:
    """Run `@pytest.mark.anyio` tests on asyncio only (trio is not installed)."""
    return "asyncio"


@pytest.fixture(scope="session")
def migrated_database_url() -> Iterator[str]:
    """Conninfo of a fresh `brain_test_<random>` database with all migrations applied."""
    with temporary_database(services.require(services.DATABASE_URL)) as url:
        yield url


@pytest.fixture
def empty_database_url() -> Iterator[str]:
    """Conninfo of a fresh database of the test's own, with no migrations applied."""
    with temporary_database(services.require(services.DATABASE_URL), migrate=False) as url:
        yield url


@pytest.fixture
def pg_conn(migrated_database_url: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """A connection to the migrated database; whatever the test writes is rolled back."""
    with rolled_back_connection(migrated_database_url) as conn:
        yield conn
