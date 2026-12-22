from collections.abc import Iterator

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.extraction.job_support import World


@pytest.fixture
def world() -> Iterator[World]:
    """A migrated database of this test alone, since records are shared by blob."""
    with temporary_database(services.database_url()) as url:
        yield World(url)
