import pytest

from tests.api.conftest import aconn, db_url
from tests.core.conftest import s3_env
from tests.search.conftest import both, world, zoekt

# The databases, the bucket and the engines are those of the other suites' fixtures.
__all__ = ["aconn", "both", "db_url", "s3_env", "world", "zoekt"]


@pytest.fixture(params=["2026-07-28", "2025-11-25"], ids=["modern", "legacy"])
def mode(request: pytest.FixtureRequest) -> str:
    """The two protocol modes a client can speak: self-contained requests, and the handshake era."""
    return str(request.param)
