"""The request to an app inside the process, without any server around it (``docs/work/M13-27.md``
criterion 2). Synthetic data only."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.core.asgi_call import Answer, get, values

pytestmark = pytest.mark.anyio


def start(status: int = 200, *headers: tuple[bytes, bytes]) -> Message:
    return {"type": "http.response.start", "status": status, "headers": list(headers)}


def answering(*messages: Message) -> ASGIApp:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        for message in messages:
            await send(message)

    return app


async def test_the_whole_request_that_an_app_gets() -> None:
    """Nothing is added to the headers given, and one that comes twice is sent twice, as it is."""
    asked: list[Scope] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        asked.append(dict(scope))
        asked.append(dict(await receive()))
        await send(start())
        await send({"type": "http.response.body"})

    headers = [(b"X-Twice", b"a"), (b"x-twice", b"b"), (b"other", b"\xe9")]
    query = [("q", "a&b=c d/\u00e9"), ("q", "")]
    await get(app, "/one/two", query, headers, ("198.51.100.7", 1))
    assert asked == [
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/one/two",
            "raw_path": b"/one/two",
            "query_string": b"q=a%26b%3Dc%20d%2F%C3%A9&q=",
            "root_path": "",
            "headers": [(b"X-Twice", b"a"), (b"x-twice", b"b"), (b"other", b"\xe9")],
            "client": ("198.51.100.7", 1),
            "server": None,
            "state": {},
        },
        {"type": "http.request", "body": b"", "more_body": False},
    ]


async def test_the_state_of_one_request_is_not_that_of_the_next() -> None:
    kept: list[Any] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        kept.append(dict(scope["state"]))
        scope["state"]["caller"] = "alice"
        await send(start())
        await send({"type": "http.response.body"})

    for _ in range(2):
        await get(app, "/", (), [], None)
    assert kept == [{}, {}]


async def test_an_answer_in_parts_with_a_header_that_comes_twice() -> None:
    app = answering(
        start(201, (b"Set-Thing", b"a"), (b"x", b"y"), (b"set-thing", b"\xe9")),
        {"type": "http.response.body", "body": b"on", "more_body": True},
        {"type": "http.response.body", "more_body": True},
        {"type": "http.response.body", "body": b"e"},
    )
    answer = await get(app, "/", (), [], None)
    assert answer == Answer(
        201, [(b"Set-Thing", b"a"), (b"x", b"y"), (b"set-thing", b"\xe9")], b"one"
    )
    assert values(answer.headers, b"set-thing") == ["a", "\u00e9"]
    assert values(answer.headers, b"thing") == []


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [start()],
        [start(), {"type": "http.response.body", "body": b"part", "more_body": True}],
    ],
    ids=["nothing", "no body", "no end"],
)
async def test_an_answer_without_an_end_is_none(messages: list[Message]) -> None:
    with pytest.raises(RuntimeError, match="no whole answer"):
        await get(answering(*messages), "/", (), [], None)


async def test_the_caller_leaves_only_after_the_answer() -> None:
    """Until the answer has ended, a second ``receive`` waits: an app may watch for a client that
    goes away, and must not take the end of the request's body for one."""
    told: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await receive()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await receive()
        await send(start())
        await send({"type": "http.response.body", "more_body": True})
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await receive()
        await send({"type": "http.response.body"})
        told.append(await receive())

    await get(app, "/", (), [], None)
    assert told == [{"type": "http.disconnect"}]


async def test_an_exception_of_the_app_is_the_callers() -> None:
    class Broken(Exception):
        pass

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        raise Broken

    with pytest.raises(Broken):
        await get(app, "/", (), [], None)


def test_an_answer_shows_its_status_only() -> None:
    answer = Answer(200, [(b"x", b"CANARY")], b"CANARY")
    assert repr(answer) == str(answer) == "<Answer 200>"
    with pytest.raises(dataclasses.FrozenInstanceError):
        answer.status = 500  # type: ignore[misc]
