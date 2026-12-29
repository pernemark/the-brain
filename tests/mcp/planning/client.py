"""The SDK's own client, as a caller with a bearer token."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp.client.streamable_http import streamable_http_client

from mcp import Client
from tests.mcp.planning.checker import Call


@asynccontextmanager
async def client(url: str, token: str, mode: Any = "auto") -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60, trust_env=False) as wire,
        Client(streamable_http_client(f"{url}/mcp", http_client=wire), mode=mode) as made,
    ):
        yield made


@asynccontextmanager
async def connected(url: str, token: str, mode: Any = "auto") -> AsyncIterator[Call]:
    """A :data:`Call` to the server at ``url``."""
    async with client(url, token, mode) as mcp:

        async def call(name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
            result = await mcp.call_tool(name, arguments)
            (content,) = result.content
            assert content.type == "text"
            return bool(result.is_error), content.text

        yield call
