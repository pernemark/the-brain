"""One large body at a time before the app that parses it (``docs/work/M13-34.md``, decisions 1
and 5).

An MCP server of the platform has one event loop, and the SDK parses a body on it, as well as what
is around the arguments of a tool. So of many large bodies that are there at once each would hold
back whatever else the process answers. The edge of a server gives them to the SDK in turns
(:func:`serve_in_turn`), and the turn is over as soon as the body has been parsed: when the handler
of a tool begins (:func:`body_is_parsed`), when the answer begins, or when the request ends.

What makes the line is the edge's: :class:`Line`, or one with a pause (``brain.operations``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.core.asgi_edge import Gone

_END: Final = "brain.core.body_turns.end"
LOOK_ROUNDS: Final = 10
"""How long :func:`still_there` looks. The server's word that the client has left needs 5 rounds to
come through the operator app (counted): its middleware asks for it in a group of tasks of its own.
The readers' server has no middleware there."""

End = Callable[[], None]
"""Ends a turn before its request does."""


class NoTurn(Exception):
    """The turn did not come in time. Fixed text."""


def once(act: Callable[[], None]) -> End:
    """``act``, but only the first call does anything: a turn that was given back can be that of
    another by then."""
    left = [act]

    def end() -> None:
        while left:
            left.pop()()

    return end


class Line:
    """Built once per app. One at a time, in the order in which they came; who has waited for
    ``longest`` seconds gets :class:`NoTurn`."""

    def __init__(self, longest: float) -> None:
        self._longest = longest
        self._line = asyncio.Lock()

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[End]:
        try:
            async with asyncio.timeout(self._longest):
                await self._line.acquire()
                try:
                    # The event loop goes round once for each turn. Without it all that are there
                    # have theirs in one round: from here to the end of a turn nothing waits.
                    await asyncio.sleep(0)
                except BaseException:
                    self._line.release()
                    raise
        except TimeoutError:
            raise NoTurn from None
        end = once(self._line.release)
        try:
            yield end
        finally:
            end()


@asynccontextmanager
async def still_there(receive: Receive) -> AsyncIterator[Receive]:
    """:class:`Gone` when the client of a request, whose body has been read, has left; else the
    ``receive`` to use for the rest of the request in place of the given one. It does not wait for
    the client: the look takes :data:`LOOK_ROUNDS` rounds of the event loop at most.

    The question of the look is not taken back, since its answer can be on its way through a
    middleware: whoever asks first gets it, and only then the given one is asked again. When it was
    an error, the given one is never asked again: every later question gets that same error."""
    asked = asyncio.ensure_future(receive())
    try:
        for _ in range(LOOK_ROUNDS):
            if asked.done():
                break
            await asyncio.sleep(0)
        if asked.done() and not asked.exception() and asked.result()["type"] == "http.disconnect":
            raise Gone
        first = [asked]

        async def after() -> Message:
            if first:
                message = await asyncio.shield(asked)  # who asks may be cancelled and ask again
                if first:
                    first.clear()
                    return message
            return await receive()

        yield after
    finally:
        asked.cancel()
        await asyncio.wait([asked])
        if not asked.cancelled():
            asked.exception()  # read, or asyncio logs it


async def serve_in_turn(
    turn: AbstractAsyncContextManager[End], app: ASGIApp, scope: Scope, receive: Receive, send: Send
) -> None:
    """``app`` with the request ``scope``, whose body is there, when its ``turn`` has come. It
    writes its key into ``scope``, which must be the one that the app is given.

    :class:`Gone` when the client has left by then. Such a body is not parsed:
    clients that leave and come again at once would fill the line with bodies that nobody waits
    for."""
    async with turn as end:

        async def send_and_end(message: Message) -> None:
            # Before the message goes on: ``send`` waits for as long as a client does not read.
            if message["type"] == "http.response.start":
                end()
            await send(message)

        async with still_there(receive) as receive_after:
            scope[_END] = end
            await app(scope, receive_after, send_and_end)


def body_is_parsed(scope: Scope) -> None:
    """The handler of a tool has begun with the call that ``scope`` carried, so its turn is over,
    if it had one. Not for the handler of the list: the SDK can run that one inside a call, before
    its last look at the body."""
    end: End | None = scope.get(_END)
    if end is not None:
        end()
