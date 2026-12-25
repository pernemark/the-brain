"""The request to an app inside the process, without any server around it (``docs/work/M13-27.md``
criterion 2; with a method, a body and a door: ``docs/work/M13-15.md`` decisions 3 and 5).
Synthetic data only."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.core.asgi_call import OPERATOR_DOOR, Answer, get, request, values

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


async def scopes_of(call: Callable[[ASGIApp], Awaitable[Answer]]) -> tuple[Scope, Message]:
    """The scope and the body that an app gets from ``call``."""
    asked: list[Any] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        asked.extend((dict(scope), await receive()))
        await send(start())
        await send({"type": "http.response.body"})

    await call(app)
    scope, message = asked
    return scope, message


async def test_a_method_and_a_body_change_nothing_else() -> None:
    headers = [(b"a", b"b")]
    query = [("q", "x")]
    got, empty = await scopes_of(lambda app: get(app, "/p", query, headers, None))
    same = await scopes_of(lambda app: request(app, "GET", "/p", query, headers, None))
    assert same == (got, empty)
    posted, body = await scopes_of(
        lambda app: request(app, "POST", "/p", query, headers, None, body=b"\x00{}")
    )
    assert posted == {**got, "method": "POST"}
    assert body == {"type": "http.request", "body": b"\x00{}", "more_body": False}


async def test_only_a_caller_that_names_a_door_puts_one_into_the_scope() -> None:
    """A server builds a scope from the network, so a header or a query is never this key."""
    key = OPERATOR_DOOR.encode()
    for call in (get, partial(request, method="GET")):
        scope, _ = await scopes_of(
            lambda app, call=call: call(  # type: ignore[misc]
                app, path="/", query=[(OPERATOR_DOOR, "mcp")], headers=[(key, b"mcp")], client=None
            )
        )
        assert OPERATOR_DOOR not in scope
    plain, body = await scopes_of(lambda app: get(app, "/", (), [], None))
    opened = await scopes_of(lambda app: request(app, "GET", "/", (), [], None, door="mcp"))
    assert opened == ({**plain, OPERATOR_DOOR: "mcp"}, body)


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
