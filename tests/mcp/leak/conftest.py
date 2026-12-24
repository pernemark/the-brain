from collections.abc import AsyncIterator

import pytest

from tests.api.leak.conftest import blobs, leak
from tests.api.leak.world import ApiLeakWorld
from tests.mcp.leak.surface import McpApp, serving_mcp
from tests.mcp.support import LEGACY

# The world is that of the leak suite of the read API.
__all__ = ["blobs", "leak"]


@pytest.fixture
async def app(leak: ApiLeakWorld) -> AsyncIterator[McpApp]:
    """One process of the MCP server, asked over one connection."""
    async with serving_mcp(leak.both, socket=True) as made:
        yield made


@pytest.fixture
async def legacy(leak: ApiLeakWorld) -> AsyncIterator[McpApp]:
    """The same, asked by a client of the handshake era."""
    async with serving_mcp(leak.both, socket=True, mode=LEGACY) as made:
        yield made
