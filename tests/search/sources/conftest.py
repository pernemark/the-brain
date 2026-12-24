"""One world for the tests of this directory that only read: building it syncs six sources.

The event loop has the package's scope with it, so the world's connections live as long as it does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.search.sources.world import World, build


@pytest.fixture(scope="package")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="package")
async def sources_world(anyio_backend: str) -> AsyncIterator[World]:
    async with build() as world:
        yield world
