"""Large bodies in turns, in many orders of what clients, apps and the line can do
(``docs/work/M13-37.md`` criteria 1 to 3): with the line of the readers' edge and with that of the
operators'. The orders are random and the same in every run, and the clock is made up. Synthetic
data only."""

from __future__ import annotations

import asyncio
import random
import selectors
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Final

import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.core.asgi_edge import Gone
from brain.core.body_turns import End, Line, NoTurn, body_is_parsed, serve_in_turn
from brain.mcp.edge import TURNS_AT_ONCE
from brain.operations.mcp_edge import LOOK_ROUNDS
from brain.operations.mcp_limits import RateLimited
from brain.operations.mcp_turns import Turns

LONGEST: Final = 10.0
HEARD: Final = 14
"""Rounds of the event loop after which the word that a client has left has come through every layer
of these tests, and the line has acted on it."""
ASKED: Final = 7
"""Questions to a client that are open at the same time: six in 10 seconds, and one of the look."""
LEFT: Final = "http.disconnect"


class Clock(selectors.DefaultSelector):
    """In place of a wait the clock jumps to the next moment at which something is due."""

    now = 1000.0
    rounds = 0

    def select(self, timeout: float | None = None) -> Any:
        assert timeout is not None, "all wait for ever"
        self.now += timeout
        self.rounds += 1
        return super().select(0)


class Loop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.clock = Clock()
        super().__init__(self.clock)

    def time(self) -> float:
        return self.clock.now


@dataclass
class Client:
    """What it says after its body, and what the app has heard of it."""

    clock: Clock
    layers: int
    says: asyncio.Queue[Message] = field(default_factory=asyncio.Queue)
    said: list[Message] = field(default_factory=list)
    heard: list[Message] = field(default_factory=list)
    left: int | None = None
    asked: int = 0

    def say(self, kind: str) -> None:
        told = {"type": kind, "number": len(self.said)}
        self.said.append(told)
        self.says.put_nowait(told)
        if kind == LEFT:
            self.left = self.clock.rounds

    async def _receive(self) -> Message:
        self.asked += 1
        assert self.asked <= ASKED
        try:
            return await self.says.get()
        finally:
            self.asked -= 1

    def receive(self) -> Receive:
        """Through middlewares that each ask in a task of their own. A message that is on its way
        there is lost with a question that is cancelled."""
        receive: Receive = self._receive
        for _ in range(self.layers):

            async def asked(inner: Callable[[], Awaitable[Message]] = receive) -> Message:
                return await asyncio.ensure_future(inner())

            receive = asked
        return receive

    def known_to_be_gone(self) -> bool:
        return (
            self.left is not None
            and self.said[0]["type"] == LEFT
            and self.clock.rounds - self.left > HEARD
        )


class Order:
    def __init__(
        self,
        seed: int,
        clock: Clock,
        turn: Callable[[], AbstractAsyncContextManager[End]],
        places: int,
        look: int,
    ) -> None:
        self.chance = random.Random(seed)
        self.clock, self.turn, self.places, self.look = clock, turn, places, look
        self.slow = self.chance.choice([0.0, 0.5])  # how many bodies take long
        self.at_work: set[int] = set()
        self.begun: list[int] = []

    async def some_time(self) -> None:
        if self.chance.random() < 0.7:
            for _ in range(self.chance.randrange(9)):
                await asyncio.sleep(0)
        else:
            await asyncio.sleep(self.chance.choice([0.01, 0.5, 6.0]))

    async def talks(self, client: Client) -> None:
        for _ in range(self.chance.choice([0, 0, 0, 1, 2])):
            await self.some_time()
            client.say("http.request")
        if self.chance.random() < 0.6:
            await self.some_time()
            client.say(LEFT)

    async def listens(self, client: Client, receive: Receive) -> None:
        """The app: its first question it gives up now and then, and asks again."""

        async def hear() -> None:
            client.heard.append(await receive())

        for _ in range(self.chance.randrange(3)):
            question = asyncio.create_task(hear())
            await self.some_time()
            question.cancel()
            await asyncio.wait([question])
            if client.heard:
                break
        async with asyncio.timeout(LONGEST):
            while len(client.heard) < len(client.said):
                await hear()

    async def request(self, number: int, client: Client) -> None:
        how = self.chance.choice(["the handler", "the answer", "an error", "the end"])

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            assert not client.known_to_be_gone()
            self.begun.append(number)
            self.at_work.add(number)
            assert len(self.at_work) <= self.places
            try:
                await self.some_time()
                if self.chance.random() < self.slow:
                    await asyncio.sleep(7)
                if how == "the handler":
                    self.at_work.discard(number)
                    body_is_parsed(scope)
                elif how == "the answer":
                    await send({"type": "http.response.start", "status": 200, "headers": []})
                await self.listens(client, receive)
                if how == "an error":
                    raise ValueError(number)
            finally:
                self.at_work.discard(number)

        async def send(_: Message) -> None:
            self.at_work.discard(number)  # its turn is over before the client is given anything
            await self.some_time()

        since = self.clock.now
        try:
            await serve_in_turn(self.turn(), app, {}, client.receive(), send, look=self.look)
        except Gone:
            assert (client.left is None, number in self.begun) == (False, False)
        except (NoTurn, RateLimited):
            assert number not in self.begun
            assert self.clock.now - since == pytest.approx(LONGEST)
        except ValueError:
            assert how == "an error"

    async def cancels(self, request: asyncio.Task[None]) -> None:
        await self.some_time()
        request.cancel()

    async def run(self, count: int) -> None:
        apart = self.chance.choice([0.1, 0.7])
        clients = [Client(self.clock, self.chance.randrange(3)) for _ in range(count)]
        requests, others = [], []
        for number, client in enumerate(clients):
            requests.append(asyncio.create_task(self.request(number, client)))
            others.append(asyncio.create_task(self.talks(client)))
            if self.chance.random() < 0.15:
                others.append(asyncio.create_task(self.cancels(requests[-1])))
            if self.chance.random() < apart:
                await self.some_time()
        await asyncio.gather(*others)
        for ended in await asyncio.gather(*requests, return_exceptions=True):
            if ended is not None and not isinstance(ended, asyncio.CancelledError):
                raise ended
        assert self.begun == sorted(self.begun)  # in the order in which they came
        for client in clients:  # nothing is lost, told twice or out of order
            assert client.heard == client.said[: len(client.heard)]
        assert asyncio.all_tasks() == {asyncio.current_task()}
        async with AsyncExitStack() as held:  # every turn has come back, and none more
            for _ in range(self.places):
                await held.enter_async_context(self.turn())
            with pytest.raises((NoTurn, RateLimited)):
                await held.enter_async_context(self.turn())


def in_an_order(seed: int, edge: str) -> None:
    with asyncio.Runner(loop_factory=Loop) as runner:
        loop: Any = runner.get_loop()
        clock: Clock = loop.clock
        if edge == "readers":
            order = Order(seed, clock, Line(LONGEST, TURNS_AT_ONCE).turn, TURNS_AT_ONCE, 0)
        else:
            turns = Turns(LONGEST, loop.time)
            order = Order(seed, clock, turns.short_turn, 1, LOOK_ROUNDS)
        runner.run(order.run(30))


class StopsReading:
    """A server that reads a connection on only when it is asked again, once a byte has come behind
    the body. So does uvicorn."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.asked: list[float] = []
        self.reads = True
        self.left = False
        self.told = asyncio.Event()

    async def receive(self) -> Message:
        self.asked.append(self.clock.now - 1000)
        self.reads = True
        self.look()
        await self.told.wait()
        return {"type": LEFT}

    def look(self) -> None:
        if self.reads and self.left:
            self.told.set()


@pytest.mark.parametrize(("leaves", "heard"), [(0.1, 0.25), (0.3, 0.75), (5.0, 7.75), (8.0, 10.0)])
def test_a_client_that_waits_is_asked_again(leaves: float, heard: float) -> None:
    """It leaves with a byte behind its body, and is out of the line before a turn comes free."""

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        raise AssertionError

    async def send(_: Message) -> None: ...

    async def order(clock: Clock) -> list[float]:
        line, client = Line(LONGEST, 1), StopsReading(clock)
        async with line.turn():
            waits = asyncio.create_task(
                serve_in_turn(line.turn(), app, {}, client.receive, send, look=0)
            )
            await asyncio.sleep(leaves)
            client.reads, client.left = False, True
            await asyncio.wait([waits])
            assert type(waits.exception()) is (Gone if heard < LONGEST else NoTurn)
            assert clock.now - 1000 == pytest.approx(heard)
        return client.asked

    with asyncio.Runner(loop_factory=Loop) as runner:
        loop: Any = runner.get_loop()
        asked = runner.run(order(loop.clock))
    assert asked == pytest.approx([at for at in (0, 0.25, 0.75, 1.75, 3.75, 7.75) if at <= heard])


@pytest.mark.parametrize("look", [0, LOOK_ROUNDS], ids=["readers", "operators"])
def test_the_look_asks_again(look: int) -> None:
    """The byte and the end came since the last question, and now the turn comes."""
    begun: list[int] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        begun.append(1)

    async def send(_: Message) -> None: ...

    async def order(clock: Clock) -> None:
        line, client = Line(LONGEST, 1), StopsReading(clock)
        async with line.turn():
            waits = asyncio.create_task(
                serve_in_turn(line.turn(), app, {}, client.receive, send, look=look)
            )
            await asyncio.sleep(0.1)
            client.reads, client.left = False, True
        await asyncio.wait([waits])
        assert (type(waits.exception()) is Gone, len(begun)) == ((True, 0) if look else (False, 1))

    with asyncio.Runner(loop_factory=Loop) as runner:
        loop: Any = runner.get_loop()
        runner.run(order(loop.clock))


@pytest.mark.parametrize(
    ("look", "asked"), [(0, 1), (LOOK_ROUNDS, 2)], ids=["readers", "operators"]
)
def test_nobody_is_asked_again_once_the_turn_has_come(look: int, asked: int) -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await asyncio.sleep(5)

    async def send(_: Message) -> None: ...

    async def order(clock: Clock) -> None:
        client = StopsReading(clock)
        await serve_in_turn(Line(LONGEST, 1).turn(), app, {}, client.receive, send, look=look)
        await asyncio.sleep(5)
        assert client.asked == [pytest.approx(0)] * asked
        assert asyncio.all_tasks() == {asyncio.current_task()}

    with asyncio.Runner(loop_factory=Loop) as runner:
        loop: Any = runner.get_loop()
        runner.run(order(loop.clock))


@pytest.mark.parametrize("edge", ["readers", "operators"])
@pytest.mark.parametrize("seed", range(40))
def test_no_order_loses_a_word_or_a_turn(seed: int, edge: str) -> None:
    in_an_order(seed, edge)
