"""What every request to ``POST /mcp`` of the operator app meets before the SDK
(``docs/work/M13-15.md`` decision 4).

The app's route has answered every other method (405). Then, in this order, and the first that does
not hold answers: there is no ``Origin`` header (403: no browser is a client); phase one of the
operator check for the door ``mcp`` (401, 403, 503), whatever the request asks for; fewer than
:data:`AT_ONCE` requests that came so far are under way (503, at once and with nothing read);
the body is at most :data:`MAX_BODY_BYTES` and has come within ``BRAIN_OPERATOR_TIMEOUT_SECONDS``
(413, 503); and what it holds beside the arguments of a tool is at most :data:`MAX_ENVELOPE_BYTES`
(413). So nobody without the token makes the process hold a body or takes a place, and whoever
has it makes it hold a few megabytes of bodies at most. The console's routes have no part in this.

**A large body takes a turn** (``docs/work/M13-34.md``): the SDK parses a body on the one event loop
that also answers the page, before any limit of ``mcp_limits`` sees the call. So of the bodies of
more than :data:`SMALL_BODY_BYTES` one is parsed at a time, with a pause after it (``mcp_turns``).
Its turn ends when the handler of a tool begins, when the answer begins or when the request ends,
whichever is first (``brain.core.body_turns``). At most :data:`LARGE_AT_ONCE` of them are held at
once, so that the other places are left to small ones, the emergency stop among them. Whoever finds
these taken, or waits too long for a turn, gets 503, and nothing was done.

When a tool call is refused by the operator app (a disabled identity), it notes the status with
``brain.core.asgi_edge.refuse_request``, and the whole request is answered with that status.

Every answer has ``Cache-Control: no-store`` exactly once. An exception ends here: 503, and its
class name in the log; never a second answer after one that has started.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Final

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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
from brain.core.body_turns import serve_in_turn
from brain.operations import operator_access
from brain.operations.mcp_limits import RateLimited
from brain.operations.mcp_turns import Turns
from brain.operations.operator_read import OperatorReads

MAX_BODY_BYTES: Final = 320 * 1024
"""The largest body of a console action (256 KiB) and what the protocol puts around it."""
AT_ONCE: Final = 16
"""The requests with a good token that are held at once, from before the body to the end of the
answer. It is more than the calls at once of ``mcp_limits``, so a client learns of those first."""
MAX_ENVELOPE_BYTES: Final = 2 * 1024
"""The name of the client, its capabilities and the id: an ordinary one has a few hundred bytes. The
SDK walks these several times, and with nested lists they cost far more than the arguments."""
SMALL_BODY_BYTES: Final = 8 * 1024
"""The largest body that waits for no turn: every tool's but those with settings."""
LARGE_AT_ONCE: Final = 4
"""The large bodies that are held at once, from the end of their reading to the end of the answer.
The places left are as many as ``disable_source`` can use (``mcp_limits``)."""
LOOK_ROUNDS: Final = 10
"""How long a turn that has come waits for the word that its client has left, in rounds of the event
loop. The server's word needs 5 to come through the operator app (counted): its middleware asks for
it in a group of tasks of its own."""

_log = logging.getLogger("brain.operations.mcp")


async def _answer(made: JSONResponse, send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": made.status_code,
            "headers": made.raw_headers,
        }
    )
    await send({"type": "http.response.body", "body": made.body})


async def _refuse(status: int, send: Send) -> None:
    """The fixed refusal ``status`` (401 or 403), which a tool call noted."""
    await _answer(operator_access.refused(status), send)


class Edge:
    """The ASGI app of the route: ``tools`` is the SDK's app."""

    def __init__(self, tools: ASGIApp, reads: OperatorReads) -> None:
        self._tools = tools
        self._reads = reads
        self._held = 0
        self._large = 0
        self._turns = Turns(reads.timeout)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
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
        except Gone:
            pass  # nobody reads the answer; the app around this one needs one all the same
        except Exception as exc:
            error = type(exc).__name__
        if error:
            _log.error("request not served", extra={"fields": {"error": error}})
        if not started:
            await _answer(operator_access.refused(503), send_out)

    async def _serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        refused: JSONResponse | None = None
        try:
            await self._admit(scope)
        except HTTPException as made:
            refused = operator_access.refused(made.status_code)
        if refused is not None:
            await _answer(refused, send)
            return
        self._held += 1  # nothing is awaited between the look at it and this line
        try:
            await self._serve_admitted(scope, receive, send)
        finally:
            self._held -= 1

    async def _admit(self, scope: Scope) -> None:
        """Nothing for a request that gets a place; else the refusal of the first check that does
        not hold."""
        if values(scope["headers"], b"origin"):
            raise operator_access.refusal(403)
        await self._reads.authenticate(
            values(scope["headers"], b"authorization"), operator_access.MCP
        )
        if self._held >= AT_ONCE:
            raise operator_access.unavailable("TooManyRequests")

    async def _serve_admitted(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = b""
        refused: JSONResponse | None = None
        try:
            body = await self._body(receive)
        except TooLarge:
            refused = JSONResponse({"detail": "too_large"}, 413)
        except HTTPException as made:
            refused = operator_access.refused(made.status_code)
        if refused is not None:
            await _answer(refused, send)
        elif len(body) <= SMALL_BODY_BYTES:
            await self._ask(body, scope, receive, send)
        elif self._large >= LARGE_AT_ONCE:
            await _answer(operator_access.refused(503), send)
        else:
            self._large += 1  # nothing is awaited between the look at it and this line
            try:
                await self._ask_in_turn(body, scope, receive, send)
            finally:
                self._large -= 1

    async def _ask_in_turn(self, body: bytes, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            app, turn = partial(self._ask, body), self._turns.short_turn()
            await serve_in_turn(turn, app, scope, receive, send, look=LOOK_ROUNDS)
            return
        except RateLimited:
            pass
        await _answer(operator_access.refused(503), send)

    async def _ask(self, body: bytes, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            check_envelope(body, MAX_ENVELOPE_BYTES)
        except TooLarge:
            await _answer(JSONResponse({"detail": "too_large"}, 413), send)
            return
        await self._tools(scope, read_already(body, receive), unless_refused(scope, send, _refuse))

    async def _body(self, receive: Receive) -> bytes:
        try:
            async with asyncio.timeout(self._reads.timeout):
                return await read_body(receive, MAX_BODY_BYTES)
        except TimeoutError:
            pass
        raise operator_access.unavailable("BodyTimeout")
