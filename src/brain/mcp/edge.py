"""What every request of the listener meets before the SDK (``docs/work/M10-7.md`` decision 3).

``GET /healthz`` and ``GET /readyz`` are answered by the read API's app. Everything else goes
through these checks in this order, and the first that does not hold answers: the path is
:data:`PATH` (404), the method is ``POST`` (405), there is no ``Origin`` header (403: no browser is
a client), there is exactly one well-formed bearer token (the read API's 401), the body is at most
:data:`MAX_BODY_BYTES` (413), and what it holds beside the arguments of a tool is at most
:data:`MAX_ENVELOPE_BYTES` (413). Only then does the SDK see the request, its body already read.

**A body of more than** :data:`SMALL_BODY_BYTES` **takes a turn** for the last check and for the
SDK's parse (``docs/work/M13-34.md`` decision 5, ``docs/work/M13-37.md``): at most
:data:`TURNS_AT_ONCE` at a time, in the order in which they came, without a pause, so that a small
call and the health routes go on between them. The turn is over before the read API is asked
(``brain.core.body_turns``), so no reader waits for another's search. A client that leaves is out of
the line at once. Whoever has waited for :data:`LONGEST_WAIT` seconds gets 503, and nothing was
asked.

The token is not verified here: a tool call passes it on to the read API, and nothing else that the
SDK answers depends on the caller. When the read API refuses the caller, the tool notes the status
with ``brain.core.asgi_edge.refuse_request``, and the whole request is answered with that status in
place of the SDK's answer, so that a client can renew its token.

Every answer has ``Cache-Control: no-store`` exactly once. An exception ends here: 503, and its
class name in the log.
"""

from __future__ import annotations

import logging
from functools import partial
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
    check_envelope,
    no_store,
    read_already,
    read_body,
    unless_refused,
)
from brain.core.body_turns import Line, NoTurn, serve_in_turn
from brain.core.identity import MAX_CREDENTIAL_LENGTH

PATH: Final = "/mcp"
HEALTH: Final = frozenset({"/healthz", "/readyz"})
MAX_BODY_BYTES: Final = 16 * 1024
"""The SDK parses a body before anything verifies the token. It is enough for every ordinary call:
the longest one has about 12 KB in UTF-8. The read API's routes accept a few longer ones, such as a
``read`` with 100 sources and a revision of control characters (19.9 KB)."""
MAX_ENVELOPE_BYTES: Final = 4 * 1024
"""The name of the client, its capabilities and the id: an ordinary one has a few hundred bytes."""
SMALL_BODY_BYTES: Final = 2 * 1024
"""The largest body that waits for no turn: an ordinary call has less."""
TURNS_AT_ONCE: Final = 4
"""The larger bodies that have a turn at once. One at a time, a client that floods with small and
large bodies shut out the large ones of everybody else; without a bound, the health routes."""
LONGEST_WAIT: Final = 10.0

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
        self._line = Line(LONGEST_WAIT, TURNS_AT_ONCE)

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
        elif len(body) <= SMALL_BODY_BYTES:
            await self._ask(body, scope, receive, send)
        else:
            await self._ask_in_turn(body, scope, receive, send)

    async def _ask_in_turn(self, body: bytes, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            app, turn = partial(self._ask, body), self._line.turn()
            # No look: there is no middleware before this app, so what is known by now decides.
            await serve_in_turn(turn, app, scope, receive, send, look=0)
            return
        except NoTurn:
            pass
        await _answer(refusal(503), send)

    async def _ask(self, body: bytes, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            check_envelope(body, MAX_ENVELOPE_BYTES)
        except TooLarge:
            await _answer(HTTPException(413, "too_large"), send)
            return
        await self._tools(scope, read_already(body, receive), unless_refused(scope, send, _refuse))
