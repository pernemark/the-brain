"""What every request of the listener meets before the SDK (``docs/work/M10-7.md`` decision 3).

``GET /healthz`` and ``GET /readyz`` are answered by the read API's app. Everything else goes
through these checks in this order, and the first that does not hold answers: the path is
:data:`PATH` (404), the method is ``POST`` (405), there is no ``Origin`` header (403: no browser is
a client), there is exactly one well-formed bearer token (the read API's 401), and the body is at
most :data:`MAX_BODY_BYTES` (413). Only then does the SDK see the request, its body already read.

The token is not verified here: a tool call passes it on to the read API, and nothing else that the
SDK answers depends on the caller. When the read API refuses the caller, the tool notes the status
with ``brain.core.asgi_edge.refuse_request``, and the whole request is answered with that status in
place of the SDK's answer, so that a client can renew its token.

Every answer has ``Cache-Control: no-store`` exactly once. An exception ends here: 503, and its
class name in the log.
"""

from __future__ import annotations

import logging
from typing import Final

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.api.refusals import refusal
from brain.api.run_headers import InvalidRunHeader, bearer_token
from brain.core.asgi_call import values
from brain.core.asgi_edge import (
    Gone,
    TooLarge,
    no_store,
    read_already,
    read_body,
    unless_refused,
)
from brain.core.identity import MAX_CREDENTIAL_LENGTH

PATH: Final = "/mcp"
HEALTH: Final = frozenset({"/healthz", "/readyz"})
MAX_BODY_BYTES: Final = 64 * 1024

_log = logging.getLogger("brain.mcp.edge")


def _token_ok(scope: Scope) -> bool:
    try:
        token = bearer_token(values(scope["headers"], b"authorization"))
    except InvalidRunHeader:
        return False
    return len(token) <= MAX_CREDENTIAL_LENGTH


def _refusal(scope: Scope) -> HTTPException | None:
    """The first check that does not hold, before the body."""
    if scope["path"] != PATH:
        return refusal(404)
    if scope["method"] != "POST":
        return HTTPException(405, "method_not_allowed", {"Allow": "POST"})
    if values(scope["headers"], b"origin"):
        return refusal(403)
    if not _token_ok(scope):
        return refusal(401)
    return None


async def _answer(refused: HTTPException, send: Send) -> None:
    made = JSONResponse({"detail": refused.detail}, refused.status_code, refused.headers)
    await send(
        {
            "type": "http.response.start",
            "status": made.status_code,
            "headers": made.raw_headers,
        }
    )
    await send({"type": "http.response.body", "body": made.body})


async def _refuse(status: int, send: Send) -> None:
    """The read API's fixed refusal ``status`` (401 or 403), which a tool call noted.

    The SDK sends an answer only when the call has ended, so nothing has been sent by then."""
    await _answer(refusal(status), send)


class Edge:
    """The ASGI app of the listener: ``tools`` is the SDK's app and ``api`` the read API's."""

    def __init__(self, tools: ASGIApp, api: ASGIApp) -> None:
        self._tools = tools
        self._api = api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # the listener serves no WebSocket
            return
        started = False
        send_no_store = no_store(send)

        async def send_out(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send_no_store(message)

        error = ""
        try:
            await self._serve(dict(scope), receive, send_out)
            return
        except Gone:
            return
        except Exception as exc:
            error = type(exc).__name__
        _log.error("request not served", extra={"fields": {"error": error}})
        if not started:
            await _answer(refusal(503), send_out)

    async def _serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] == "GET" and scope["path"] in HEALTH:
            await self._api(scope, receive, send)
            return
        refused = _refusal(scope)
        body = b""
        if refused is None:
            try:
                body = await read_body(receive, MAX_BODY_BYTES)
            except TooLarge:
                refused = HTTPException(413, "too_large")
        if refused is not None:
            await _answer(refused, send)
            return
        await self._tools(scope, read_already(body, receive), unless_refused(scope, send, _refuse))
