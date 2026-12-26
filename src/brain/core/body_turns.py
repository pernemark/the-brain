"""A few large bodies at a time before the app that parses them (``docs/work/M13-34.md``, decisions
1 and 5, and ``docs/work/M13-37.md``).

An MCP server of the platform has one event loop, and the SDK parses a body on it, as well as what
is around the arguments of a tool. So of many large bodies that are there at once each would hold
back whatever else the process answers. The edge of a server gives them to the SDK in turns
(:func:`serve_in_turn`), and the turn is over as soon as the body has been parsed: when the handler
of a tool begins (:func:`body_is_parsed`), when the answer begins, or when the request ends.

Only a client that is still there stands in the line: who leaves is out of it, and nobody waits for
his turn. What makes the line is the edge's: :class:`Line`, or one with a pause
(``brain.operations``).
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.core.asgi_edge import Gone

_END: Final = "brain.core.body_turns.end"
AGAIN: Final = 0.25
"""The seconds after which a client that waits in the line is asked again whether it is there."""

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


class _Client:
    """The client of a request whose body has been read: whether it has left, asked ahead of the
    app. No question is taken back before the request ends, since its answer can be on its way
    through a middleware: the app gets the answers, in the order in which they came.

    **One question is not enough.** When a byte comes behind the body the server stops reading the
    connection, and with it the word that the client has left, until somebody asks again."""

    def __init__(self, receive: Receive) -> None:
        self._receive = receive
        self._questions: list[asyncio.Task[None]] = []
        self._answers: deque[Message] = deque()

    def ask(self) -> asyncio.Task[None]:
        self._questions.append(asyncio.create_task(self._question()))
        return self._questions[-1]

    async def _question(self) -> None:
        self._answers.append(await self._receive())

    def has_answered(self) -> bool:
        """Or a question has failed, which says nothing about the client."""
        return any(question.done() for question in self._questions)

    def has_left(self) -> bool:
        return any(answer["type"] == "http.disconnect" for answer in self._answers)

    def was_cancelled(self) -> bool:
        return any(question.cancelled() for question in self._questions)

    async def receive(self) -> Message:
        """For the app. When a question failed, whoever asks gets its error, each time."""
        while not self._answers:
            for question in self._questions:
                if question.done():
                    question.result()
            waiting = [question for question in self._questions if not question.done()]
            if not waiting:
                return await self._receive()
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        return self._answers.popleft()

    async def end(self) -> None:
        for question in self._questions:
            question.cancel()
        await asyncio.wait(self._questions)
        for question in self._questions:
            if not question.cancelled():
                question.exception()  # read, or asyncio logs it


async def _enter(
    held: AsyncExitStack, turn: AbstractAsyncContextManager[End], client: _Client
) -> End:
    """The ``turn``, for ``held`` to leave; :class:`Gone` as soon as the ``client`` is known to have
    left. Then the wait is cancelled, and a turn that comes at the same moment is given back by
    whoever makes the line. The client is asked at once, and again after :data:`AGAIN` seconds,
    after twice as long and so on: a few times for the longest wait."""
    loop = asyncio.get_running_loop()
    timer: asyncio.TimerHandle | None = None
    waits = True

    def answered(_: object) -> None:
        nonlocal waits
        if waits and client.has_left():
            waits = False  # an answer that comes later may not set the limit again
            line.reschedule(0)  # over now

    def ask(again: float) -> None:
        nonlocal timer
        if not client.has_answered():
            client.ask().add_done_callback(answered)
            timer = loop.call_later(again, ask, 2 * again)

    try:
        # No limit of time: it tells the cancel of ``answered`` from one of the request itself.
        async with asyncio.timeout(None) as line:
            ask(AGAIN)
            return await held.enter_async_context(turn)
    except TimeoutError:
        raise Gone from None
    finally:
        waits = False
        if timer is not None:
            timer.cancel()


@asynccontextmanager
async def in_turn(
    turn: AbstractAsyncContextManager[End], receive: Receive, look: int
) -> AsyncIterator[tuple[End, Receive]]:
    """The ``turn`` of a request whose body has been read: what ends it early, and the ``receive``
    to use for the rest of the request in place of the given one. :class:`Gone` when the client has
    left before the turn, or by then.

    The client is asked when its body joins the line, and while it waits there. With a ``look`` it
    is asked once more when the turn has come, and has so many rounds of the event loop at most for
    its answer: as many as the server's word needs through the middleware of the app."""
    client = _Client(receive)
    try:
        async with AsyncExitStack() as held:
            end = await _enter(held, turn, client)
            if look and not client.has_answered():
                client.ask()
            for _ in range(look):
                if client.has_answered():
                    break
                await asyncio.sleep(0)
            if client.was_cancelled():
                raise asyncio.CancelledError  # by whoever ends the server's side of the request
            if client.has_left():
                raise Gone
            yield end, client.receive
    finally:
        await client.end()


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
