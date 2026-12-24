"""The MCP server as a ``Surface`` of the leak suite of the read API (M10-8 decision 1): the same
world, questions and oracle, each question one tool call. SYNTHETIC DATA ONLY.

An :class:`McpAnswer` is the whole HTTP answer of the listener, and beside it the answer of the
route that the tool gave, so that the checks of ``tests/api/leak`` read it as they read a route's.
Two answers are equal only when both are: every byte that the SDK put around the text too.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Final, Literal
from uuid import UUID

import httpx
from starlette.types import ASGIApp, Receive, Scope, Send

from brain.api.refusals import RATE_LIMITED
from brain.config import Settings
from brain.mcp import tool_texts
from brain.mcp.server import create_mcp_app
from tests.api.leak.surface import Answer, Question, Run, token_of
from tests.api.leak.world import App, serving
from tests.api.read_support import Reads
from tests.api.run_support import REQUEST_ID
from tests.mcp.support import (
    CLIENT,
    LEGACY,
    META,
    MODERN,
    Headers,
    listening,
    message,
    protocol_headers,
)
from tests.search.combined_support import Both

Way = Literal["header", "argument", "narrowed"]
"""How a run names its sources: the header ``X-Brain-Sources``, the argument ``sources``, or the
argument with a header that names more."""

SCOPE: Final = "X-Brain-Sources"
# Of uvicorn. Any other ``server`` is compared like the rest.
_LISTENER: Final = (b"server", b"uvicorn")
_LISTS: Final = frozenset({"types"})
# The routes' statuses that are a tool error, by its text.
_STATUS: Final = {
    "invalid_request": 400,
    "invalid_sources": 400,
    "not_found": 404,
    "unavailable": 503,
}
# What the newest protocol version puts beside a result.
_AROUND: Final[dict[str, dict[str, Any]]] = {
    MODERN: {
        "resultType": "complete",
        "_meta": {f"{META}serverInfo": {"name": tool_texts.NAME, "version": tool_texts.VERSION}},
    },
    LEGACY: {},
}


@dataclass(frozen=True)
class McpAnswer(Answer):
    """``status`` and ``body`` are the route's, read from the tool's text; ``http_status``,
    ``headers`` and ``outer`` are what the client got."""

    http_status: int = 0
    outer: bytes = field(default=b"", repr=False)

    @property
    def text(self) -> str:
        """All of it, in both forms: a mark could be hidden by the escapes of one of them."""
        return f"{super().text} {self.outer.decode()}"


@dataclass(frozen=True)
class Rpc(Question):
    """A message that is no plain question: any method, or a call with ``arguments`` that no route
    would be asked with. ``item`` is the id that it names, for the oracle."""

    method: str = "tools/call"
    sent: str = "{}"  # the parameters as JSON, so that a question can be compared and hashed
    name: str | None = None


def rpc(method: str, item: UUID | None = None, name: str | None = None, /, **sent: Any) -> Rpc:
    return Rpc("read", item, (), method, json.dumps(sent), name)


def call(name: str, item: UUID | None = None, /, **arguments: Any) -> Rpc:
    """The tool ``name`` with ``arguments`` as they are given, and ``item`` as its asset."""
    asset = {} if item is None else {"asset": str(item)}
    return rpc("tools/call", item, name, name=name, arguments={**asset, **arguments})


def tool_text(outer: bytes, mode: str) -> tuple[str, bool]:
    """The one text of a tool's answer and whether it is an error. There is nothing else in it."""
    parsed = json.loads(outer)
    result = parsed.pop("result")
    assert parsed == {"jsonrpc": "2.0", "id": 1}
    (content,), error = result.pop("content"), result.pop("isError")
    assert result == _AROUND[mode]
    text = content.pop("text")
    assert content == {"type": "text"}
    assert (type(text), type(error)) == (str, bool)
    return text, error


def _as_the_route(outer: bytes, mode: str) -> tuple[int, tuple[tuple[bytes, bytes], ...], bytes]:
    text, error = tool_text(outer, mode)
    if not error:
        return 200, (), text.encode()
    detail, _, seconds = text.partition(" ")
    body = json.dumps({"detail": detail}, separators=(",", ":")).encode()
    if detail == RATE_LIMITED:
        return 429, ((b"retry-after", seconds.encode()),), body
    assert text == detail
    return _STATUS[detail], (), body


def _value(name: str, value: str) -> Any:
    if name in _LISTS:
        return value.split(",")
    return int(value) if value.lstrip("-").isdecimal() else value


@dataclass
class McpSurface:
    """The tools of ``create_mcp_app``."""

    client: httpx.AsyncClient
    reads: Reads
    mode: str = MODERN
    way: Way = "header"
    # Named in the header beside the sources of the run, for the way ``narrowed``.
    wide: str = ""
    extra: Headers = field(default_factory=list)

    def caller(self, run: Run) -> Headers:
        return [
            ("X-Request-ID", REQUEST_ID),
            ("Authorization", f"Bearer {token_of(self.reads, run)}"),
            *self.extra,
        ]

    async def _whole(
        self, headers: Headers, method: str, params: Any, name: str | None
    ) -> tuple[int, tuple[tuple[bytes, bytes], ...], bytes]:
        body = json.dumps(message(method, params, self.mode)).encode()
        sent = [*protocol_headers(method, name, self.mode), *headers]
        response = await self.client.post("/mcp", content=body, headers=sent)
        kept = tuple(
            pair
            for pair in response.headers.raw
            if pair[0].lower() != b"date" and pair != _LISTENER
        )
        return response.status_code, kept, response.content

    async def ask(self, run: Run, question: Question) -> McpAnswer:
        own = self.caller(run)
        if isinstance(question, Rpc):
            if run.sources is not None:
                own.append((SCOPE, run.sources))
            status, headers, outer = await self._whole(
                own, question.method, json.loads(question.sent), question.name
            )
            return McpAnswer(status, headers, outer, status, outer)
        arguments: dict[str, Any] = {name: _value(name, value) for name, value in question.params}
        if question.item is not None:
            arguments["asset"] = str(question.item)
        if run.sources is not None:
            if self.way != "argument":
                own.append((SCOPE, run.sources + self.wide))
            if self.way != "header":
                arguments["sources"] = run.sources.split(",") if run.sources else []
        name = question.operation
        params = {"name": name, "arguments": arguments}
        status, headers, outer = await self._whole(own, "tools/call", params, name)
        if status != 200:
            assert status in (401, 403)
            return McpAnswer(status, headers, outer, status, outer)
        route, more, body = _as_the_route(outer, self.mode)
        return McpAnswer(route, (*headers, *more), body, status, outer)


class Counting:
    """Notes each connection that a request came over."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.peers: set[tuple[str, int]] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.peers.add(tuple(scope["client"]))
        await self.app(scope, receive, send)


@dataclass
class McpApp(App):
    """The app of the world, and the MCP server around it."""

    peers: set[tuple[str, int]] = field(default_factory=set)

    @property
    def mcp(self) -> McpSurface:
        surface = self.surface
        assert isinstance(surface, McpSurface)
        return surface


@asynccontextmanager
async def serving_mcp(
    both: Both,
    *,
    mode: str = MODERN,
    socket: bool = False,
    extra: Headers | None = None,
    **given: Any,
) -> AsyncIterator[McpApp]:
    """``serving``, asked through one process of the MCP server: over ASGI, or over ``socket``,
    a loopback listener that has one connection for the whole of it."""
    async with serving(both, **given) as app:
        server = create_mcp_app(Settings(), app.reads.app)
        counting = Counting(server)

        def made(client: httpx.AsyncClient) -> McpApp:
            def over(reads: Reads) -> McpSurface:
                return McpSurface(client, reads, mode, extra=extra or [])

            again = partial(serving_mcp, mode=mode, socket=socket, extra=extra)
            return McpApp(**{**vars(app), "over": over, "serve": again}, peers=counting.peers)

        async with server.lifespan_context(server):
            if not socket:
                transport = httpx.ASGITransport(counting, client=CLIENT)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    yield made(client)
                return
            one = httpx.Limits(max_connections=1, keepalive_expiry=None)
            async with (
                listening(counting, timeout_keep_alive=3600) as url,
                httpx.AsyncClient(base_url=url, limits=one, timeout=60) as client,
            ):
                yield made(client)


def by(surface: McpSurface, way: Way, *, wide: str = "", mode: str | None = None) -> McpSurface:
    """The same server and connection, asked in another way."""
    return replace(surface, way=way, wide=wide, mode=mode or surface.mode)
