from collections.abc import AsyncIterator

import pytest

from brain.core.s3_content_store import S3ContentStore
from tests.api.leak.world import ApiLeakWorld, App, build, serving
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider
from tests.search.combined_support import Both
from tests.search.conftest import both, world, zoekt

__all__ = ["both", "world", "zoekt"]


@pytest.fixture
def blobs(both: Both, s3_env: S3Env) -> S3ContentStore:
    """The real store, with the ledger of this test's database."""
    return S3ContentStore(s3_env.settings, provider(both.world.connect.url))


@pytest.fixture
async def leak(both: Both, blobs: S3ContentStore) -> ApiLeakWorld:
    """The visible part of the world alone."""
    return await build(both, blobs)


@pytest.fixture
async def app(leak: ApiLeakWorld) -> AsyncIterator[App]:
    async with serving(leak.both) as made:
        yield made
