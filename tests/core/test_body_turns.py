"""A few large bodies at a time before the app that parses them (``docs/work/M13-34.md`` criteria 2
and 3, ``docs/work/M13-37.md`` criteria 1 to 3), with small apps and by ASGI messages alone.
Synthetic data only."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.core.asgi_edge import Gone
from brain.core.body_turns import (
    Line,
    NoTurn,
    body_is_parsed,
    in_turn,
    once,
    serve_in_turn,
)

pytestmark = pytest.mark.anyio

FOR_EVER = 1e6
LOOK = 10  # as the operators' edge has it
START: Message = {"type": "http.response.start", "status": 200, "headers": []}
GONE: Message = {"type": "http.disconnect"}
MORE: Message = {"type": "more"}
BODY: Message = {"type": "http.response.body", "body": b""}


async def settled() -> None:
    for _ in range(4 * LOOK):
        await asyncio.sleep(0)


async def nothing() -> Message:
    """The client is still there, and says no more."""
    await asyncio.Event().wait()
    raise AssertionError


class Requests:
    """Requests in one line. The app of each does ``act`` and then waits until it is let go."""

    def __init__(self, longest: float = FOR_EVER, places: int = 1) -> None:
        self.line = Line(longest, places)
        self.begun: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.sent: list[str] = []

    async def come(
        self, name: str, act: str = "", receive: Receive = nothing, look: int = LOOK
    ) -> None:
        gate = self.gates[name] = asyncio.Event()

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            self.begun.append(name)
            if act == "the handler of a tool":
                body_is_parsed(scope)
            elif act:
                await send(START)
                await send(BODY)
            await gate.wait()
            body_is_parsed(scope)  # once more, when the turn can be that of another
            if name.startswith("raises"):
                raise ValueError(name)

        async def send(message: Message) -> None:
            self.sent.append(message["type"])
            if act == "an answer that nobody reads":
                await asyncio.Event().wait()

        self.tasks[name] = asyncio.create_task(
            serve_in_turn(self.line.turn(), app, {}, receive, send, look=look)
        )
        await settled()

    async def end(self, name: str) -> None:
        self.gates[name].set()
        await asyncio.wait([self.tasks[name]])
        await settled()


async def test_they_begin_one_by_one_in_the_order_in_which_they_came() -> None:
    made = Requests()
    for name in "abc":
        await made.come(name)
    assert made.begun == ["a"]
    await made.end("a")
    assert made.begun == ["a", "b"]
    await made.end("b")
    assert made.begun == ["a", "b", "c"]


async def test_four_have_a_turn_at_once_and_the_order_is_kept() -> None:
    made = Requests(places=4)
    for name in "abcdefg":
        await made.come(name)
    assert "".join(made.begun) == "abcd"
    for name, begun in (("c", "abcde"), ("a", "abcdef"), ("e", "abcdefg")):
        await made.end(name)
        assert "".join(made.begun) == begun


@pytest.mark.parametrize("places", [1, 4])
async def test_no_more_bodies_than_places_are_parsed_in_one_round_of_the_event_loop(
    places: int,
) -> None:
    """The ``sleep(0)`` at the beginning of a turn. Here the turns end with nothing awaited, and all
    are there at once: without it they would all pass in one round, and whatever else is ready would
    wait for all of them."""
    line, rounds, parsed = Line(FOR_EVER, places), 0, []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        parsed.append(rounds)
        body_is_parsed(scope)

    async def send(_: Message) -> None: ...

    tasks = [
        asyncio.create_task(serve_in_turn(line.turn(), app, {}, nothing, send, look=0))
        for _ in range(9)
    ]
    while not all(each.done() for each in tasks):
        rounds += 1
        await asyncio.sleep(0)
    assert len(parsed) == 9
    assert max(Counter(parsed).values()) == places, parsed


@pytest.mark.parametrize(
    "act", ["the handler of a tool", "an answer", "an answer that nobody reads"]
)
async def test_a_turn_is_over_before_its_request(act: str) -> None:
    made = Requests()
    await made.come("a", act)
    assert not made.tasks["a"].done()
    await made.come("b")
    assert made.begun == ["a", "b"]
    await made.come("c")  # the turn of ``b``, which the end of ``a`` does not give back
    if act == "an answer that nobody reads":
        assert made.sent == ["http.response.start"]
        made.tasks["a"].cancel()
        await settled()
    else:
        await made.end("a")
    assert made.begun == ["a", "b"]
    await made.end("b")
    assert made.begun == ["a", "b", "c"]


@pytest.mark.parametrize("how", ["raises", "cancelled at work", "cancelled while it waits"])
async def test_the_next_one_begins_however_the_last_one_ended(how: str) -> None:
    made = Requests()
    for name in ("raises", "b", "c"):
        await made.come(name)
    if how == "raises":
        await made.end("raises")
        assert isinstance(made.tasks["raises"].exception(), ValueError)
    elif how == "cancelled at work":
        made.tasks["raises"].cancel()
        await settled()
    else:
        made.tasks["b"].cancel()
        await settled()
        assert made.begun == ["raises"]
        await made.end("raises")
        assert made.begun == ["raises", "c"]
        return
    assert made.begun == ["raises", "b"]


async def test_one_that_is_cancelled_as_its_turn_comes_gives_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Between the lock and the round of the event loop that it lets go by."""
    made = Requests()
    real, stopped = asyncio.sleep, asyncio.Event()

    async def held(_: float) -> None:
        stopped.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patched:
        patched.setattr("brain.core.body_turns.asyncio.sleep", held)
        waits = asyncio.create_task(made.line.turn().__aenter__())
        async with asyncio.timeout(20):
            await stopped.wait()
        waits.cancel()
        await asyncio.wait([waits])
    assert asyncio.sleep is real
    await made.come("a")
    assert made.begun == ["a"]


class Client:
    """One that is there until it leaves."""

    def __init__(self) -> None:
        self._left = asyncio.Event()
        self.leave = self._left.set

    async def receive(self) -> Message:
        await self._left.wait()
        return GONE


LOOKS = pytest.mark.parametrize("look", [0, LOOK], ids=["readers", "operators"])


@LOOKS
async def test_who_leaves_while_he_waits_is_out_of_the_line_at_once(look: int) -> None:
    """Before a turn comes free, and without a turn for his body."""
    made, clients = Requests(), [Client() for _ in range(100)]
    await made.come("a")
    for number, client in enumerate(clients):
        await made.come(f"leaves {number}", receive=client.receive, look=look)
    await made.come("b", look=look)
    for client in clients:
        client.leave()
    await settled()
    left = [made.tasks[f"leaves {number}"] for number in range(100)]
    assert all(each.done() and type(each.exception()) is Gone for each in left)
    assert made.begun == ["a"]
    await made.end("a")
    assert made.begun == ["a", "b"]


@LOOKS
@pytest.mark.parametrize("places", [1, 4])
@pytest.mark.parametrize("after", range(-6, 15))
@pytest.mark.parametrize("first", [True, False], ids=["the word first", "the turn first"])
async def test_one_that_leaves_as_its_turn_comes_gives_it_back(
    look: int, places: int, after: int, first: bool
) -> None:
    """``after`` so many rounds of the event loop from the end of the turn before; in the same round
    in either order."""
    made, client = Requests(places=places), Client()
    held = [f"held {number}" for number in range(places)]
    for name in held:
        await made.come(name)
    await made.come("leaves", receive=client.receive, look=look)
    await made.come("next", look=look)
    for number in range(-6, 15):
        if number == after and first:
            client.leave()
        if number == 0:
            made.gates[held[0]].set()
        if number == after and not first:
            client.leave()
        await asyncio.sleep(0)
    await settled()
    if "leaves" in made.begun:  # its body was parsed before the word of its leaving was there
        assert after > 0
        await made.end("leaves")
    else:
        assert type(made.tasks["leaves"].exception()) is Gone
    assert made.begun[places:].count("leaves") <= 1
    assert made.begun[-1] == "next"
    for name in (*held[1:], "next"):
        await made.end(name)
    for number in range(places + 1):  # and every turn has come back
        await made.come(f"later {number}")
    assert made.begun[-places:] == [f"later {number}" for number in range(places)]


async def test_what_is_known_when_the_turn_comes_decides_without_a_look() -> None:
    """The word comes a round after the turn: the body is parsed, once, and the app is told."""
    rounds, begun, told = 0, [], []

    async def receive() -> Message:
        for _ in range(3):
            await asyncio.sleep(0)
        return GONE

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        begun.append(rounds)
        told.append(await receive())

    async def send(_: Message) -> None: ...

    line = Line(FOR_EVER, 1)
    task = asyncio.create_task(serve_in_turn(line.turn(), app, {}, receive, send, look=0))
    while not task.done():
        rounds += 1
        await asyncio.sleep(0)
    assert (begun, told) == ([2], [GONE])  # one round for the turn


async def test_who_waits_too_long_begins_nothing() -> None:
    made = Requests(longest=0.01)
    await made.come("a")
    await made.come("b")
    with pytest.raises(NoTurn) as told:
        await made.tasks["b"]
    assert (str(told.value), told.value.__cause__) == ("", None)
    await made.end("a")
    await made.come("c")
    assert made.begun == ["a", "c"]


def test_a_request_without_a_turn_ends_none() -> None:
    body_is_parsed({"type": "http"})


def test_only_the_first_call_does_anything() -> None:
    done: list[int] = []
    act = once(lambda: done.append(1))
    act()
    act()
    assert done == [1]


# --- the look whether the client is still there ---------------------------------------------------


@asynccontextmanager
async def still_there(receive: Receive, look: int = LOOK) -> AsyncIterator[Receive]:
    """In a line where nobody waits: the look alone."""
    async with in_turn(Line(FOR_EVER, 1).turn(), receive, look) as (_, after):
        yield after


def receiving(left: list[Message]) -> Receive:
    async def receive() -> Message:
        return left.pop(0)

    return receive


async def look(receive: Receive) -> None:
    async with still_there(receive):
        raise AssertionError("still there")


def through_layers(receive: Receive, layers: int) -> Receive:
    """``receive`` behind a middleware that asks in tasks of its own."""
    for _ in range(layers):

        async def asked(inner: Receive = receive) -> Message:
            return await asyncio.ensure_future(inner())

        receive = asked
    return receive


@pytest.mark.parametrize("layers", [0, 2])
async def test_a_client_that_has_left_is_seen_at_once(layers: int) -> None:
    left = [GONE]
    with pytest.raises(Gone):
        await look(through_layers(receiving(left), layers))
    assert left == []


async def test_a_client_that_is_there_is_not_waited_for_and_nothing_is_lost() -> None:
    came: asyncio.Queue[Message] = asyncio.Queue()
    async with asyncio.timeout(20), still_there(came.get) as receive:  # it says nothing
        came.put_nowait(MORE)
        came.put_nowait(GONE)
        assert [await receive(), await receive()] == [MORE, GONE]
    came.put_nowait(MORE)  # one that says something else is still there
    came.put_nowait(GONE)
    async with asyncio.timeout(20), still_there(came.get) as receive:
        assert [await receive(), await receive()] == [MORE, GONE]


async def test_the_client_is_asked_once_at_a_time_and_a_question_can_be_given_up() -> None:
    came: asyncio.Queue[Message] = asyncio.Queue()
    asking: list[int] = []

    async def receive() -> Message:
        assert not asking
        asking.append(1)
        try:
            return await came.get()
        finally:
            asking.clear()

    async with asyncio.timeout(20), still_there(receive, 0) as after:
        given_up, first, second = (asyncio.create_task(collect(after)) for _ in range(3))
        await asyncio.sleep(0)
        given_up.cancel()
        await asyncio.wait([given_up])
        came.put_nowait({"type": "1"})
        await asyncio.wait([first])
        came.put_nowait({"type": "2"})
        assert [await first, await second] == [{"type": "1"}, {"type": "2"}]


async def collect(receive: Receive) -> Message:
    return await receive()


@pytest.mark.parametrize("how", ["ends", "raises", "is cancelled"])
async def test_the_look_leaves_no_question_behind(how: str) -> None:
    asked: list[asyncio.Task[Any] | None] = []

    async def receive() -> Message:
        asked.append(asyncio.current_task())
        await asyncio.Event().wait()
        raise AssertionError

    async def request() -> None:
        async with still_there(receive):
            if how == "raises":
                raise ValueError
            if how == "is cancelled":
                await asyncio.Event().wait()

    task = asyncio.create_task(request())
    await settled()
    task.cancel()
    await asyncio.wait([task])
    assert task.cancelled() is (how == "is cancelled")
    assert how != "raises" or type(task.exception()) is ValueError
    assert asked[0] is not None
    assert asked[0].cancelled()


async def fails() -> Message:
    raise ValueError("synthetic")


async def test_a_look_that_fails_decides_nothing() -> None:
    """The request gets its answer; the error is that of whoever asks the client next."""
    sent: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send(START)

    async def send(message: Message) -> None:
        sent.append(message)

    await serve_in_turn(Line(FOR_EVER, 1).turn(), app, {}, fails, send, look=LOOK)
    assert sent == [START]
    async with still_there(fails) as receive:
        with pytest.raises(ValueError, match="synthetic"):
            await receive()


async def test_what_was_read_before_an_error_is_handed_on() -> None:
    left = [MORE]

    async def receive() -> Message:
        return left.pop() if left else await fails()

    async with still_there(receive) as after:
        assert await after() == MORE
        with pytest.raises(ValueError, match="synthetic"):
            await after()


async def cancelled() -> Message:
    raise asyncio.CancelledError


@pytest.mark.parametrize("receive", [nothing, cancelled])
async def test_a_look_that_is_cancelled_ends_the_request(receive: Receive) -> None:
    asked: list[int] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        asked.append(1)

    async def send(_: Message) -> None: ...

    line = Line(FOR_EVER, 1)
    task = asyncio.create_task(serve_in_turn(line.turn(), app, {}, receive, send, look=LOOK))
    for _ in range(LOOK // 2):  # at the look, or before it has begun
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.wait([task])
    assert (task.cancelled(), asked) == (True, [])
    async with line.turn():  # and the turn is over
        pass


# --- two questions that are open at once ----------------------------------------------------------


class Asked:
    """A client that answers each question when the test lets it."""

    def __init__(self) -> None:
        self.answers: list[asyncio.Future[Message]] = []

    async def receive(self) -> Message:
        self.answers.append(asyncio.get_running_loop().create_future())
        return await self.answers[-1]

    async def both(self) -> None:
        async with asyncio.timeout(20):
            while len(self.answers) < 2:
                await asyncio.sleep(0)


async def test_a_second_word_that_he_has_left_finds_the_wait_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In another round than the first, while the line still ends its wait: asyncio would raise for
    a limit of time that has run out and is set again."""
    monkeypatch.setattr("brain.core.body_turns.AGAIN", 0)
    errors: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, error: errors.append(error))
    client, ending, let_go = Asked(), asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def turn() -> AsyncIterator[Any]:
        try:
            await asyncio.Event().wait()
        finally:
            ending.set()
            await let_go.wait()
        yield None

    async def wait() -> None:
        async with in_turn(turn(), client.receive, 0):
            raise AssertionError

    task = asyncio.create_task(wait())
    await client.both()
    client.answers[0].set_result(GONE)
    async with asyncio.timeout(20):
        await ending.wait()
    client.answers[1].set_result(GONE)
    await settled()
    let_go.set()
    with pytest.raises(Gone):
        await task
    assert errors == []


async def test_an_answer_comes_before_the_error_of_a_later_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("brain.core.body_turns.AGAIN", 0)
    made, client, told = Requests(), Asked(), []
    await made.come("a")

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        told.append(await receive())
        with pytest.raises(ValueError, match="synthetic"):
            await receive()
        told.append(MORE)

    async def send(_: Message) -> None: ...

    task = asyncio.create_task(
        serve_in_turn(made.line.turn(), app, {}, client.receive, send, look=0)
    )
    await client.both()
    client.answers[1].set_exception(ValueError("synthetic"))
    client.answers[0].set_result(BODY)
    await settled()
    await made.end("a")
    await task
    assert told == [BODY, MORE]
