"""The MCP server: the SDK's transport and three tools, each one request to the read API.

``create_mcp_app`` holds the one app of ``brain.api.app.create_app`` that this process has, and
never exposes it. A tool call is one ``GET`` to it (``brain.core.asgi_call``) with the headers of
the request itself, so identity, limits, permission checks and envelopes exist once, there; this
module decides nothing about who may see what. Nothing of a caller is kept between two requests:
the transport is stateless, and a tool's handler reads the caller from its own request only.

The handlers let no exception through: the SDK would log it with its message.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

from fastapi import FastAPI
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
)
from starlette.routing import Router
from starlette.types import ASGIApp, Scope

from brain.api.app import create_app
from brain.api.refusals import RATE_LIMITED, UNAVAILABLE
from brain.config import Settings
from brain.core.asgi_call import Answer, get, values
from brain.core.asgi_edge import refuse_request
from brain.core.body_turns import body_is_parsed
from brain.core.identity import CallerAuthenticator
from brain.mcp import tool_texts
from brain.mcp.edge import MAX_BODY_BYTES, Edge
from brain.mcp.inner_call import SOURCES, forwarded
from brain.mcp.tool_args_policy import Refused, api_call

_FIXED: Final = frozenset({400, 404, 429, 503})
"""The statuses of the read API that are a tool error with the route's own detail."""
_SCHEMAS: Final = {tool.name: tool.input_schema for tool in tool_texts.TOOLS}
"""Given to the SDK by name. Without it the SDK asks the handler of the list inside every call and
validates what is around the arguments three times (``docs/work/M13-34.md`` decision 4). For a name
that it does not know the SDK gets ``None``: an exception it would log with the name."""

_log = logging.getLogger("brain.mcp")


def _quiet_sdk() -> None:
    """At ``DEBUG`` the SDK logs a body it cannot parse, with its text, and the method names that
    a client chose. Its warnings and errors stay (``tests/mcp/test_quiet.py``)."""
    logging.getLogger("mcp").setLevel(logging.WARNING)


def _result(text: str, *, error: bool) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=error)


def _detail(answer: Answer) -> str:
    """The route's fixed detail; after ``rate_limited`` the seconds to wait."""
    found = json.loads(answer.body)["detail"]
    if type(found) is not str:
        raise TypeError("a refusal of the read API has no detail")
    if found == RATE_LIMITED:
        (seconds,) = values(answer.headers, b"retry-after")
        return f"{found} {seconds}"
    return found


class _Tools:
    """The handlers. They hold the read API's app and nothing of a caller."""

    def __init__(self, api: ASGIApp) -> None:
        self._api = api

    async def listed(
        self, ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=list(tool_texts.TOOLS))

    async def call(
        self, ctx: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        error = ""
        request: Any = ctx.request  # the HTTP request that carries this one call
        try:
            body_is_parsed(request.scope)
            return await self._call(request.scope, params)
        except Refused as refused:
            return _result(refused.detail, error=True)
        except Exception as exc:
            error = type(exc).__name__
        _log.error("tool call failed", extra={"fields": {"error": error}})
        return _result(UNAVAILABLE, error=True)

    async def _call(self, scope: Scope, params: CallToolRequestParams) -> CallToolResult:
        own = scope["headers"]
        made = api_call(params.name, params.arguments, values(own, SOURCES))
        headers = forwarded(own, made.sources)
        answer = await get(self._api, made.path, made.query, headers, scope.get("client"))
        if answer.status == 200:
            return _result(answer.body.decode("utf-8"), error=False)
        if answer.status in (401, 403):
            refuse_request(scope, answer.status)
        elif answer.status in _FIXED:
            return _result(_detail(answer), error=True)
        return _result(UNAVAILABLE, error=True)


def create_mcp_app(
    settings: Settings,
    api: FastAPI | None = None,
    *,
    authenticator: CallerAuthenticator | None = None,
) -> Router:
    """The app of the listener. ``api`` is the read API's app, for tests; by default it is built
    from ``settings`` with ``authenticator``, without which every run is refused (401). Its
    lifespan runs inside this app's."""
    _quiet_sdk()
    inner = create_app(settings, authenticator=authenticator) if api is None else api
    tools = _Tools(inner)
    server: Server[Any] = Server(
        tool_texts.NAME,
        version=tool_texts.VERSION,
        instructions=tool_texts.INSTRUCTIONS,
        on_list_tools=tools.listed,
        on_call_tool=tools.call,
        get_tool_input_schema=_SCHEMAS.get,
    )
    server.middleware.clear()  # the SDK's tracing: this process exports none
    transport = StreamableHTTPSessionManager(
        server,
        json_response=True,
        stateless=True,
        # The edge refuses every Origin; the SDK's own check would log the header's value.
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        max_request_body_size=MAX_BODY_BYTES,
        # A call whose client has gone runs to its end (M10-16). Cancelled as the SDK does it, at
        # every ``await``, the request that stops a statement is cut: the pool gets its place back
        # while the statement goes on in PostgreSQL, so the pool would bound nothing. The protocol
        # asks for the cancellation; the hold bound of the run ends the call instead.
        json_cancel_on_disconnect=False,
    )

    @asynccontextmanager
    async def lifespan(app: object) -> AsyncIterator[None]:
        async with inner.router.lifespan_context(inner), transport.run():
            yield

    edge = Edge(transport.handle_request, inner)
    return Router(default=edge, lifespan=lifespan, redirect_slashes=False)
