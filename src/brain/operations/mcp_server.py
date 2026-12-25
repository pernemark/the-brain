"""The operator MCP server: the SDK's transport and tools that are each one request to the operator
app (``docs/work/M13-15.md`` decisions 1, 5, 8 and 9).

It is a part of the console's app (``brain.operations.app``), at :data:`PATH`. A tool call is one
request to that same app inside the process (``brain.core.asgi_call``) through the door ``mcp``,
with the caller's own ``Authorization`` header, so the operator check, the snapshot, the bounds and
the texts exist once, in the routes; this module decides nothing. Nothing of a caller is kept
between two requests: the transport is stateless, and a handler reads the caller from its own
request only.

The handlers let no exception through: the SDK would log it with its message. Each call gives one
log record, with the name of a tool of ours, the outcome and a class name at most.

Only modules named ``mcp_*`` of this package import the SDK, and ``brain.operations.app`` imports
this one only when the server is served: ``python -m brain.operations`` never loads the SDK.
"""

from __future__ import annotations

import logging
from contextlib import AbstractAsyncContextManager
from typing import Any, Final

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
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Scope

from brain.core.asgi_call import RawHeaders, request
from brain.core.asgi_edge import refuse_request
from brain.operations import mcp_texts
from brain.operations.mcp_answer_calc import Refused
from brain.operations.mcp_args_policy import app_call
from brain.operations.mcp_edge import MAX_BODY_BYTES, Edge
from brain.operations.mcp_limits import Limits, RateLimited
from brain.operations.operator_access import MCP, UNAVAILABLE
from brain.operations.operator_read import OperatorReads
from brain.operations.operator_tools_policy import served_tools

PATH: Final = "/mcp"
FORWARDED: Final = frozenset({b"authorization", b"x-request-id"})
"""The only headers of a request that reach the app again, as they came, repeats included."""

_ERRORS: Final = frozenset({404, 409, 413, 422})
"""The statuses of the operator app that are a tool error with the route's own body."""
_SERVED: Final = served_tools()

_log = logging.getLogger("brain.operations.mcp")


def _quiet_sdk() -> None:
    """At ``DEBUG`` the SDK logs a body it cannot parse, with its text, and the method names that
    a client chose. Its warnings and errors stay (``tests/operations/test_mcp_edge.py``)."""
    logging.getLogger("mcp").setLevel(logging.WARNING)


def _result(text: str, *, error: bool) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=error)


def _forwarded(headers: RawHeaders) -> RawHeaders:
    return [pair for pair in headers if pair[0].lower() in FORWARDED]


def _note(name: str, outcome: str, error: str) -> None:
    fields = {
        "channel": "mcp",
        "tool": name if name in _SERVED else "unknown",  # else it is the client's own text
        "outcome": outcome,
    }
    level = logging.INFO
    if error:
        fields["error"] = error
        level = logging.ERROR
    _log.log(level, "tool call", extra={"fields": fields})


class _Tools:
    """The handlers. They hold the operator app and nothing of a caller."""

    def __init__(self, app: ASGIApp, reads: OperatorReads) -> None:
        self._app = app
        self._limits = Limits(reads.lost[MCP].count)

    async def listed(
        self, ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=[tool for tool in mcp_texts.TOOLS if tool.name in _SERVED])

    async def call(
        self, ctx: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        http: Any = ctx.request  # the HTTP request that carries this one call
        text, outcome, error = UNAVAILABLE, "cancelled", ""
        try:
            with self._limits.call():
                text, outcome = await self._call(http.scope, params)
        except RateLimited as limited:
            text, outcome = f"rate_limited {limited.seconds}", "rate_limited"
        except Refused as refused:
            text, outcome = refused.detail, refused.code
        except Exception as exc:
            outcome, error = UNAVAILABLE, type(exc).__name__
        finally:  # a cancelled call too: its client has gone, or the process ends
            _note(params.name, outcome, error)
        return _result(text, error=outcome != "ok")

    async def _call(self, scope: Scope, params: CallToolRequestParams) -> tuple[str, str]:
        """The text and the outcome. After a refusal of the caller the text holds nothing of the
        answer, so that nothing leaves even where the refusal does not reach the edge."""
        if params.name not in _SERVED:
            raise Refused("unknown_tool")
        made = app_call(params.name, params.arguments)
        headers = _forwarded(scope["headers"])
        answer = await request(
            self._app, "GET", made.path, made.query, headers, scope.get("client"), door=MCP
        )
        if answer.status == 200:
            return made.shown(answer.body.decode("utf-8")), "ok"
        if answer.status in (401, 403):
            refuse_request(scope, answer.status)
            return UNAVAILABLE, "refused"
        if answer.status in _ERRORS:
            return answer.body.decode("utf-8"), "error"
        return UNAVAILABLE, UNAVAILABLE


class _Route(Route):
    """Names itself in the scope, as the framework's own routes do, for the record of a request."""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        match, found = super().matches(scope)
        return match, found if match is Match.NONE else {**found, "route": self}


class OperatorMcp:
    """The server of one app. Building it opens nothing."""

    def __init__(self, app: ASGIApp, reads: OperatorReads) -> None:
        _quiet_sdk()
        tools = _Tools(app, reads)
        server: Server[Any] = Server(
            mcp_texts.NAME,
            version=mcp_texts.VERSION,
            instructions=mcp_texts.INSTRUCTIONS,
            on_list_tools=tools.listed,
            on_call_tool=tools.call,
        )
        server.middleware.clear()  # the SDK's tracing: this process exports none
        self._transport = StreamableHTTPSessionManager(
            server,
            json_response=True,
            stateless=True,
            # The edge refuses every Origin; the SDK's own check would log the header's value.
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            max_request_body_size=MAX_BODY_BYTES,
            json_cancel_on_disconnect=True,
        )
        # A class instance as the endpoint: the framework gives it the request as an ASGI app.
        self.route = _Route(PATH, Edge(self._transport.handle_request, reads), methods=["POST"])

    def running(self) -> AbstractAsyncContextManager[None]:
        """What the app's lifespan holds open. Once for each app."""
        return self._transport.run()
