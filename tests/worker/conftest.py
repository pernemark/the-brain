from collections.abc import Iterator

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.worker.support import restored_logging


@pytest.fixture
def own_database_url() -> Iterator[str]:
    """A migrated database of this test alone: no other test's sources or jobs are scheduled."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    with restored_logging():
        yield
