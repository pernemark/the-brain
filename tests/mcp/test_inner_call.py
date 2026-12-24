"""The request made inside the process (M10-7 criteria 6 and 9). Synthetic data only."""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qsl

import pytest
from starlette.requests import Request
from starlette.types import Receive, Scope, Send

from brain.core.asgi_call import Answer, get, values
from brain.mcp.inner_call import forwarded

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "text",
    [
        "a&limit=50",
        "a#b",
        "100%",
        "%2F%00",
        "a+b",
        "\"'",
        "\U0001f600 é",
        "a\u2028b",
        "a\x00\nb",
        "",
    ],
)
async def test_text_is_sent_as_it_is(text: str) -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        assert request.query_params.multi_items() == [("query", text), ("limit", "1")]
        assert parse_qsl(scope["query_string"].decode("ascii"), keep_blank_values=True) == [
            ("query", text),
            ("limit", "1"),
        ]
        assert (request.method, request.url.path, await request.body()) == ("GET", "/search", b"")
        assert scope["client"] == ("198.51.100.7", 1)
        await send({"type": "http.response.start", "status": 201, "headers": [(b"a", b"b")]})
        await send({"type": "http.response.body", "body": b"on", "more_body": True})
        await send({"type": "http.response.body", "body": b"e"})
        assert (await receive())["type"] == "http.disconnect"

    asked = (("query", text), ("limit", "1"))
    answer = await get(app, "/search", asked, [], ("198.51.100.7", 1))
    assert answer == Answer(201, [(b"a", b"b")], b"one")
    assert repr(answer) == "<Answer 201>"


async def test_an_answer_that_does_not_end_is_none() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"part", "more_body": True})

    with pytest.raises(RuntimeError):
        await get(app, "/search", (), [], None)


async def test_the_client_does_not_leave_while_the_answer_is_made() -> None:
    """A second ``receive`` waits: the API must not take the end of the request's body for a client
    that went away."""

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await receive()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body"})

    assert (await get(app, "/search", (), [], None)).status == 200


def test_the_headers_that_go_on() -> None:
    own = [
        (b"Authorization", b"Bearer a"),
        (b"authorization", b"Bearer b"),
        (b"X-Brain-Sources", b"one"),
        (b"x-brain-sources", b"two"),
        (b"cookie", b"c"),
        (b"X-Request-Id", b"r"),
        (b"x-forwarded-for", b"203.0.113.1"),
    ]
    assert forwarded(own, None) == [pair for pair in own if pair[0] != b"cookie"]
    for sources in ("", "three"):
        sent = forwarded(own, sources)
        assert values(sent, b"x-brain-sources") == [sources]
        assert values(sent, b"authorization") == ["Bearer a", "Bearer b"]
        assert len(sent) == 5
