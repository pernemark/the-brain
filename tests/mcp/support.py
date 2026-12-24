"""Harness for the MCP server's tests (M10-7). Synthetic data only.

:class:`Mcp` holds ``create_mcp_app`` around a read API app that a harness of ``tests/api`` built.
Every request that reaches that app is recorded. A call goes over ASGI, or over a loopback socket
(:func:`listening`), by hand-made JSON-RPC in both protocol modes: ``modern`` (one self-contained
request) and ``legacy`` (the handshake era). The SDK's own client is used where a test says so.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI
from starlette.routing import Router
from starlette.types import Receive, Scope, Send

from brain.api.__main__ import server_options
from brain.config import Settings
from brain.mcp.server import create_mcp_app
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.run_support import CountingAuthenticator

MODERN, LEGACY = "2026-07-28", "2025-11-25"
MODES = (MODERN, LEGACY)
META = "io.modelcontextprotocol/"
CLIENT = ("198.51.100.7", 40000)
Headers = list[tuple[str, str]]


@dataclass(frozen=True)
class Asked:
    """One request that reached the read API."""

    path: str
    query: str
    headers: list[tuple[bytes, bytes]]
    client: Any

    def values(self, name: str) -> list[str]:
        return [value.decode() for key, value in self.headers if key == name.encode()]


@dataclass(frozen=True)
class Told:
    """The text of a tool's answer."""

    text: str
    error: bool


def message(method: str, params: dict[str, Any] | None = None, mode: str = MODERN) -> Any:
    sent = dict(params or {})
    if mode == MODERN:
        sent["_meta"] = {
            f"{META}protocolVersion": MODERN,
            f"{META}clientInfo": {"name": "test", "version": "0"},
            f"{META}clientCapabilities": {},
            **sent.get("_meta", {}),
        }
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": sent}


def protocol_headers(method: str, name: str | None = None, mode: str = MODERN) -> Headers:
    sent = [
        ("Accept", "application/json, text/event-stream"),
        ("Content-Type", "application/json"),
        ("MCP-Protocol-Version", mode),
    ]
    if mode == MODERN:
        sent.append(("Mcp-Method", method))
        if name is not None:
            sent.append(("Mcp-Name", name))
    return sent


def told(response: httpx.Response) -> Told:
    """The one text of a tool's answer, and the parts of the response every answer has."""
    assert response.status_code == 200, response.text
    assert no_store(response)
    result = response.json()["result"]
    assert "structuredContent" not in result
    (content,) = result["content"]
    assert content["type"] == "text"
    return Told(content["text"], result["isError"])


def no_store(response: httpx.Response) -> bool:
    return response.headers.get_list("cache-control") == ["no-store"]


@dataclass
class Mcp:
    api: FastAPI
    app: Router
    fake: FakeAuthenticator
    authenticator: CountingAuthenticator
    asked: list[Asked] = field(default_factory=list)

    def token(self, who: str = "alice", kind: Any = "user") -> str:
        return self.fake.issue(kind, who, timedelta(hours=1))

    def bearer(self, who: str = "alice", kind: Any = "user") -> Headers:
        return [("Authorization", f"Bearer {self.token(who, kind)}")]

    @asynccontextmanager
    async def http(self, client: Any = CLIENT) -> AsyncIterator[httpx.AsyncClient]:
        transport = httpx.ASGITransport(app=self.app, client=client)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as made:
            yield made

    async def post(self, body: Any, headers: Headers, client: Any = CLIENT) -> httpx.Response:
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        async with self.http(client) as http:
            return await http.post("/mcp", content=content, headers=headers)

    async def raw_call(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        headers: Headers | None = None,
        *,
        mode: str = MODERN,
        client: Any = CLIENT,
        meta: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One tool call. ``headers`` are the caller's own, ``alice``'s token by default."""
        own = self.bearer() if headers is None else headers
        params: dict[str, Any] = {"name": name, "arguments": arguments or {}}
        if meta is not None:
            params["_meta"] = meta
        return await self.post(
            message("tools/call", params, mode),
            [*protocol_headers("tools/call", name, mode), *own],
            client,
        )

    async def call(self, *args: Any, **kwargs: Any) -> Told:
        return told(await self.raw_call(*args, **kwargs))

    async def direct(
        self, path: str, headers: Headers, client: Any = CLIENT, **params: str
    ) -> httpx.Response:
        """The route itself, asked over HTTP."""
        transport = httpx.ASGITransport(self.api, client=client)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.get(path, headers=headers, params=params)


@asynccontextmanager
async def mcp_over(
    api: FastAPI, fake: FakeAuthenticator, authenticator: CountingAuthenticator
) -> AsyncIterator[Mcp]:
    """The server over ``api``, started; its lifespan runs that of ``api``."""
    asked: list[Asked] = []
    api.add_middleware(_Recorder, asked=asked)
    app = create_mcp_app(Settings(), api)
    async with app.lifespan_context(app):
        yield Mcp(api, app, fake, authenticator, asked)


class _Recorder:
    """Outermost in the read API: notes every request but those asked directly by a test."""

    def __init__(self, app: Any, asked: list[Asked]) -> None:
        self.app = app
        self.asked = asked

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["server"] is None:  # as ``inner_call`` asks
            query = scope["query_string"].decode()
            headers = list(scope["headers"])
            self.asked.append(Asked(scope["path"], query, headers, scope["client"]))
        await self.app(scope, receive, send)


@asynccontextmanager
async def listening(app: Any, **changed: Any) -> AsyncIterator[str]:
    """``app`` behind uvicorn on a loopback port, with the service's own options but for those
    ``changed``, and without its lifespan (the caller runs it). Gives the address."""
    listener = socket.create_server(("127.0.0.1", 0))
    # As on a socket that uvicorn binds itself: else every answer waits 40 ms for the client's ACK.
    listener.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    options = {**server_options(Settings()), "ws": "none", "lifespan": "off", **changed}
    server = uvicorn.Server(uvicorn.Config(app, **options))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        while not server.started:
            assert not task.done()
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        await task
        listener.close()


async def until(condition: Any, seconds: float = 20) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.005)
