"""What every request of the listener meets before the SDK (``docs/work/M10-7.md`` decision 3).

``GET /healthz`` and ``GET /readyz`` are answered by the read API's app. Everything else goes
through these checks in this order, and the first that does not hold answers: the path is
:data:`PATH` (404), the method is ``POST`` (405), there is no ``Origin`` header (403: no browser is
a client), there is exactly one well-formed bearer token (the read API's 401), and the body is at
most :data:`MAX_BODY_BYTES` (413). Only then does the SDK see the request, its body already read.

The token is not verified here: a tool call passes it on to the read API, and nothing else that the
SDK answers depends on the caller. When the read API refuses the caller, the tool notes the status
with :func:`refuse_request`, and the whole request is answered with that status in place of the
SDK's answer, so that a client can renew its token.

Every answer has ``Cache-Control: no-store`` exactly once. An exception ends here: 503, and its
class name in the log.
"""

from __future__ import annotations

import logging
from typing import Final

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.api.refusals import NO_STORE, refusal
from brain.api.run_headers import InvalidRunHeader, bearer_token
from brain.core.identity import MAX_CREDENTIAL_LENGTH
from brain.mcp.inner_call import values

PATH: Final = "/mcp"
HEALTH: Final = frozenset({"/healthz", "/readyz"})
MAX_BODY_BYTES: Final = 64 * 1024
_REFUSED: Final = "brain.mcp.refused"

_log = logging.getLogger("brain.mcp.edge")


class _TooLarge(Exception):
    """The body is over the bound. Fixed text."""


class _Gone(Exception):
    """The client left before its body had come. Fixed text."""


def refuse_request(scope: Scope, status: int) -> None:
    """Answer the request ``scope`` with the read API's fixed refusal ``status`` (401 or 403)."""
    scope[_REFUSED] = status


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


async def _body(receive: Receive) -> bytes:
    held = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            raise _Gone
        held.extend(message.get("body", b""))
        if len(held) > MAX_BODY_BYTES:
            raise _TooLarge
        if not message.get("more_body", False):
            return bytes(held)


def _read_already(body: bytes, receive: Receive) -> Receive:
    """``receive`` with ``body`` first; after it, what the client does (it can leave)."""
    pending = [body]

    async def replay() -> Message:
        if pending:
            return {"type": "http.request", "body": pending.pop(), "more_body": False}
        return await receive()

    return replay


def _unless_refused(scope: Scope, send: Send) -> Send:
    """``send``, but the answer is the refusal that a tool call noted (:func:`refuse_request`).

    The SDK sends an answer only when the call has ended, so nothing has been sent by then."""
    replaced = False

    async def send_or_refuse(message: Message) -> None:
        nonlocal replaced
        if message["type"] == "http.response.start" and _REFUSED in scope:
            replaced = True
            await _answer(refusal(scope[_REFUSED]), send)
        elif not replaced:
            await send(message)

    return send_or_refuse


class Edge:
    """The ASGI app of the listener: ``tools`` is the SDK's app and ``api`` the read API's."""

    def __init__(self, tools: ASGIApp, api: ASGIApp) -> None:
        self._tools = tools
        self._api = api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # the listener serves no WebSocket
            return
        started = False

        async def no_store(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                sent = message.get("headers", ())
                kept = [pair for pair in sent if pair[0].lower() != b"cache-control"]
                message = {**message, "headers": [*kept, (b"cache-control", NO_STORE.encode())]}
            await send(message)

        error = ""
        try:
            await self._serve(dict(scope), receive, no_store)
            return
        except _Gone:
            return
        except Exception as exc:
            error = type(exc).__name__
        _log.error("request not served", extra={"fields": {"error": error}})
        if not started:
            await _answer(refusal(503), no_store)

    async def _serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] == "GET" and scope["path"] in HEALTH:
            await self._api(scope, receive, send)
            return
        refused = _refusal(scope)
        body = b""
        if refused is None:
            try:
                body = await _body(receive)
            except _TooLarge:
                refused = HTTPException(413, "too_large")
        if refused is not None:
            await _answer(refused, send)
            return
        await self._tools(scope, _read_already(body, receive), _unless_refused(scope, send))
