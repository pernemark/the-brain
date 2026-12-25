"""One large body at a time before the app that parses it (``docs/work/M13-34.md`` criteria 2
and 3), with small apps and by ASGI messages alone. Synthetic data only."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.core.asgi_edge import Gone
from brain.core.body_turns import (
    LOOK_ROUNDS,
    Line,
    NoTurn,
    body_is_parsed,
    once,
    serve_in_turn,
    still_there,
)

pytestmark = pytest.mark.anyio

FOR_EVER = 1e6
START: Message = {"type": "http.response.start", "status": 200, "headers": []}
GONE: Message = {"type": "http.disconnect"}
MORE: Message = {"type": "more"}
BODY: Message = {"type": "http.response.body", "body": b""}


async def settled() -> None:
    for _ in range(4 * LOOK_ROUNDS):
        await asyncio.sleep(0)


async def nothing() -> Message:
    """The client is still there, and says no more."""
    await asyncio.Event().wait()
    raise AssertionError


class Requests:
    """Requests in one line. The app of each does ``act`` and then waits until it is let go."""

    def __init__(self, longest: float = FOR_EVER) -> None:
        self.line = Line(longest)
        self.begun: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.sent: list[str] = []

    async def come(self, name: str, act: str = "") -> None:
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
            serve_in_turn(self.line.turn(), app, {}, nothing, send)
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


async def test_the_event_loop_goes_round_between_two() -> None:
    """Bodies whose turn ends with nothing awaited, all there at once: a lock alone would let them
    all pass in one round, and whatever else is ready would wait for all of them."""
    line, rounds, parsed = Line(FOR_EVER), 0, []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        parsed.append(rounds)
        body_is_parsed(scope)

    async def send(_: Message) -> None: ...

    tasks = [
        asyncio.create_task(serve_in_turn(line.turn(), app, {}, nothing, send)) for _ in range(9)
    ]
    while not all(each.done() for each in tasks):
        rounds += 1
        await asyncio.sleep(0)
    assert (len(parsed), len(set(parsed))) == (9, 9), parsed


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


async def test_a_body_whose_client_has_left_is_given_to_nobody() -> None:
    made = Requests()

    async def gone() -> Message:
        return {"type": "http.disconnect"}

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        made.begun.append("asked")

    async def send(_: Message) -> None: ...

    await made.come("a")
    left = asyncio.create_task(serve_in_turn(made.line.turn(), app, {}, gone, send))
    await made.come("b")
    assert not left.done()  # nobody looks before its turn has come
    await made.end("a")
    assert type(left.exception()) is Gone
    assert made.begun == ["a", "b"]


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
    async with still_there(came.get) as receive:  # it says nothing
        came.put_nowait(MORE)
        came.put_nowait(GONE)
        assert [await receive(), await receive()] == [MORE, GONE]
    came.put_nowait(MORE)  # one that says something else is still there
    came.put_nowait(GONE)
    async with still_there(came.get) as receive:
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

    async with still_there(receive) as after:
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

    await serve_in_turn(Line(FOR_EVER).turn(), app, {}, fails, send)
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

    line = Line(FOR_EVER)
    task = asyncio.create_task(serve_in_turn(line.turn(), app, {}, receive, send))
    for _ in range(LOOK_ROUNDS // 2):  # at the look, or before it has begun
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.wait([task])
    assert (task.cancelled(), asked) == (True, [])
    async with line.turn():  # and the turn is over
        pass
