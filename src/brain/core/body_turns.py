"""A few large bodies at a time before the app that parses them (``docs/work/M13-34.md``, decisions
1 and 5, and ``docs/work/M13-37.md``).

An MCP server of the platform has one event loop, and the SDK parses a body on it, as well as what
is around the arguments of a tool. So of many large bodies that are there at once each would hold
back whatever else the process answers. The edge of a server gives them to the SDK in turns
(:func:`serve_in_turn`), and the turn is over as soon as the body has been parsed: when the handler
of a tool begins (:func:`body_is_parsed`), when the answer begins, or when the request ends.

Only a client that is still there stands in the line: who leaves is out of it at once, and nobody
waits for his turn. What makes the line is the edge's: :class:`Line`, or one with a pause
(``brain.operations``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.core.asgi_edge import Gone

_END: Final = "brain.core.body_turns.end"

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
    """Built once per app. ``places`` have a turn at once, in the order in which they came; who has
    waited for ``longest`` seconds gets :class:`NoTurn`."""

    def __init__(self, longest: float, places: int) -> None:
        self._longest = longest
        self._line = asyncio.Semaphore(places)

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


def _has_left(asked: asyncio.Future[Message]) -> bool:
    """Not when the question failed: that says nothing about the client."""
    return asked.done() and not asked.exception() and asked.result()["type"] == "http.disconnect"


async def _enter(
    held: AsyncExitStack, turn: AbstractAsyncContextManager[End], asked: asyncio.Future[Message]
) -> End:
    """The ``turn``, for ``held`` to leave; :class:`Gone` as soon as ``asked`` says that the client
    has left. Then the wait is cancelled, and a turn that comes at the same moment is given back by
    whoever makes the line."""
    waits = True

    def answered(_: object) -> None:
        if waits and not asked.cancelled() and _has_left(asked):
            line.reschedule(0)  # over now

    try:
        # No limit of time: it tells the cancel of ``answered`` from one of the request itself.
        async with asyncio.timeout(None) as line:
            asked.add_done_callback(answered)
            return await held.enter_async_context(turn)
    except TimeoutError:
        raise Gone from None
    finally:
        waits = False


@asynccontextmanager
async def in_turn(
    turn: AbstractAsyncContextManager[End], receive: Receive, look: int
) -> AsyncIterator[tuple[End, Receive]]:
    """The ``turn`` of a request whose body has been read: what ends it early, and the ``receive``
    to use for the rest of the request in place of the given one. :class:`Gone` when the client has
    left before the turn, or by then.

    The client is asked when its body joins the line. When the turn has come and there is no answer
    yet, it gets ``look`` rounds of the event loop at most: as many as the server's word needs
    through the middleware of the app.

    The question is never taken back before the request ends, since its answer can be on its way
    through a middleware: whoever asks first gets it. When it failed, whoever asks gets that error,
    each time; else the given ``receive`` is asked from the second time on."""
    asked = asyncio.ensure_future(receive())
    first = [asked]

    async def after() -> Message:
        if first:
            message = await asyncio.shield(asked)  # who asks may be cancelled and ask again
            if first:
                first.clear()
                return message
        return await receive()

    try:
        async with AsyncExitStack() as held:
            end = await _enter(held, turn, asked)
            for _ in range(look):
                if asked.done():
                    break
                await asyncio.sleep(0)
            if _has_left(asked):
                raise Gone
            yield end, after
    finally:
        asked.cancel()
        await asyncio.wait([asked])
        if not asked.cancelled():
            asked.exception()  # read, or asyncio logs it


async def serve_in_turn(
    turn: AbstractAsyncContextManager[End],
    app: ASGIApp,
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    look: int,
) -> None:
    """``app`` with the request ``scope``, whose body is there, when its ``turn`` has come. It
    writes its key into ``scope``, which must be the one that the app is given.

    :class:`Gone` when the client has left by then (:func:`in_turn`, also for ``look``). Such a body
    is not parsed: clients that leave and come again at once would fill the line with bodies that
    nobody waits for."""
    async with in_turn(turn, receive, look) as (end, receive_after):

        async def send_and_end(message: Message) -> None:
            # Before the message goes on: ``send`` waits for as long as a client does not read.
            if message["type"] == "http.response.start":
                end()
            await send(message)

        scope[_END] = end
        await app(scope, receive_after, send_and_end)


def body_is_parsed(scope: Scope) -> None:
    """The handler of a tool has begun with the call that ``scope`` carried, so its turn is over,
    if it had one. Not for the handler of the list: the SDK can run that one inside a call, before
    its last look at the body."""
    end: End | None = scope.get(_END)
    if end is not None:
        end()
