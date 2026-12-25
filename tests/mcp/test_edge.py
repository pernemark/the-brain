"""What the listener refuses before the SDK, and the headers of every answer (M10-7 criteria 3
and 7). Synthetic data only; no database: nothing here may reach the read API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.api.app import create_app
from brain.config import Settings
from brain.core import asgi_edge
from brain.core.identity import MAX_CREDENTIAL_LENGTH
from brain.mcp import edge
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.run_support import UNAUTHORIZED_BODY, CountingAuthenticator
from tests.mcp.support import (
    LEGACY,
    MODES,
    Headers,
    Mcp,
    mcp_over,
    message,
    no_store,
    protocol_headers,
)

pytestmark = pytest.mark.anyio

GOOD: Headers = [("Authorization", "Bearer abc")]
CALL = json.dumps(message("tools/call", {"name": "search", "arguments": {"query": "x"}})).encode()
WIRE = protocol_headers("tools/call", "search")
SENT = [*WIRE, *GOOD]


@pytest.fixture
async def mcp(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Mcp]:
    """The server, which nothing may get past its edge: the SDK's app counts its requests."""
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)

    async def ready() -> bool:
        return True

    api = create_app(Settings(), {"synthetic": ready}, authenticator=counting)
    async with mcp_over(api, fake, counting) as made:
        yield made


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The requests that the SDK was given."""
    found: list[str] = []
    serve = asgi_edge.read_already

    def noted(body: bytes, receive: Receive) -> Receive:
        found.append("request")
        return serve(body, receive)

    monkeypatch.setattr(edge, "read_already", noted)
    return found


async def ask(
    mcp: Mcp, method: str = "POST", path: str = "/mcp", headers: Any = SENT, content: bytes = CALL
) -> httpx.Response:
    async with mcp.http() as http:
        return await http.request(method, path, headers=headers, content=content)


def without(*names: str) -> Headers:
    return [(name, value) for name, value in SENT if name not in names]


BIG = b" " * (edge.MAX_BODY_BYTES + 1)
ORIGIN = ("Origin", "https://example.test")
NO_TOKEN = without("Authorization")


@pytest.mark.parametrize(
    ("status", "detail", "request_"),
    [
        # each check alone
        (404, "not_found", {"path": "/"}),
        (404, "not_found", {"path": "/mcp/"}),
        (404, "not_found", {"path": "/mcp/x"}),
        (404, "not_found", {"path": "/search?query=x", "method": "GET"}),
        (404, "not_found", {"path": "/search?query=x"}),
        (404, "not_found", {"path": "/healthz"}),  # a POST
        (404, "not_found", {"path": "/readyz", "method": "HEAD"}),
        (404, "not_found", {"path": "/.well-known/oauth-protected-resource", "method": "GET"}),
        (405, "method_not_allowed", {"method": "GET"}),
        (405, "method_not_allowed", {"method": "DELETE"}),
        (405, "method_not_allowed", {"method": "OPTIONS"}),
        (405, "method_not_allowed", {"method": "PUT"}),
        (403, "forbidden", {"headers": [*SENT, ORIGIN]}),
        (403, "forbidden", {"headers": [*SENT, ("Origin", "")]}),
        (403, "forbidden", {"headers": [*SENT, ("Origin", "null")]}),
        (401, "invalid_credentials", {"headers": NO_TOKEN}),
        (413, "too_large", {"content": BIG}),
        # two that do not hold: the order
        (404, "not_found", {"path": "/x", "method": "GET", "headers": []}),
        (405, "method_not_allowed", {"method": "GET", "headers": [ORIGIN]}),
        (405, "method_not_allowed", {"method": "GET", "headers": []}),
        (403, "forbidden", {"headers": [*NO_TOKEN, ORIGIN]}),
        (401, "invalid_credentials", {"headers": NO_TOKEN, "content": BIG}),
        (413, "too_large", {"content": BIG, "headers": without("Content-Type")}),
    ],
)
async def test_the_first_check_that_fails_answers(
    mcp: Mcp, reached: list[str], status: int, detail: str, request_: dict[str, Any]
) -> None:
    response = await ask(mcp, **request_)
    assert response.status_code == status
    if request_.get("method") != "HEAD":
        assert response.json() == {"detail": detail}
    assert no_store(response)
    assert response.headers.get("allow") == ("POST" if status == 405 else None)
    assert response.headers.get("www-authenticate") == ("Bearer" if status == 401 else None)
    assert (reached, mcp.asked, mcp.authenticator.calls) == ([], [], 0)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("method", ["initialize", "ping", "tools/list", "tools/call"])
@pytest.mark.parametrize(
    "values",
    [
        [],
        ["Bearer abc", "Bearer abc"],
        [""],
        ["Bearer"],
        ["Bearer "],
        ["Basic YWxpY2U6eA=="],
        ["Bearer a b"],
        ["Bearer abc,Bearer abc"],
        [f"Bearer {'a' * (MAX_CREDENTIAL_LENGTH + 1)}"],
    ],
    ids=lambda values: str(values)[:30],
)
async def test_every_request_needs_one_well_formed_token(
    mcp: Mcp, reached: list[str], mode: str, method: str, values: list[str]
) -> None:
    """3: the read API's 401, byte for byte, before the SDK is asked."""
    params = {"name": "search", "arguments": {"query": "x"}} if method == "tools/call" else {}
    response = await mcp.post(
        message(method, params, mode),
        [
            *protocol_headers(method, params.get("name"), mode),  # type: ignore[arg-type]
            *(("Authorization", value) for value in values),
        ],
    )
    assert (response.status_code, response.content) == (401, UNAUTHORIZED_BODY)
    assert response.headers["www-authenticate"] == "Bearer"
    assert no_store(response)
    assert (reached, mcp.asked) == ([], [])


async def test_a_token_and_a_body_at_their_bounds_pass(mcp: Mcp, reached: list[str]) -> None:
    token = [("Authorization", f"Bearer {'a' * MAX_CREDENTIAL_LENGTH}")]
    body = CALL + b" " * (edge.MAX_BODY_BYTES - len(CALL))
    response = await ask(mcp, headers=[*WIRE, *token], content=body)
    assert response.status_code == 401  # of the read API: the fake does not know the token
    assert (len(reached), len(mcp.asked), mcp.authenticator.calls) == (1, 1, 1)


def broken(change: dict[str, Any]) -> bytes:
    return json.dumps({**json.loads(CALL), **change}).encode()


BATCH = b"[" + CALL + b"," + CALL + b"]"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("headers", "content"),
    [
        ([("Content-Type", "text/plain")], CALL),
        ([("Content-Type", "application/x-www-form-urlencoded")], CALL),
        ([("Accept", "text/html")], CALL),
        ([], b"{"),
        ([], b""),
        ([], b"\xff"),
        ([], b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"\\ud800"}}'),
        ([], BATCH),
        ([], b"1"),
        ([], broken({"jsonrpc": "1.0"})),
        ([], broken({"id": None})),
        ([], broken({"method": 1})),
        ([], broken({"params": []})),
    ],
)
async def test_what_the_sdk_refuses_asks_nothing(
    mcp: Mcp, mode: str, headers: Headers, content: bytes
) -> None:
    changed = {name for name, _ in headers}
    base = protocol_headers("tools/call", "search", mode)
    sent = [*(pair for pair in base if pair[0] not in changed), *headers, *GOOD]
    response = await ask(mcp, headers=sent, content=content)
    assert 400 <= response.status_code < 500 or "error" in response.json()
    assert no_store(response)
    assert (mcp.asked, mcp.authenticator.calls) == ([], 0)


@pytest.mark.parametrize("mode", MODES)
async def test_no_session_and_no_other_method(mcp: Mcp, mode: str) -> None:
    """Nothing is kept between two requests: no session id is given, and one that is sent does not
    matter. What is out of scope is not there."""
    for method in ("prompts/list", "resources/list", "resources/read", "completion/complete"):
        response = await mcp.post(
            message(method, mode=mode), [*protocol_headers(method, mode=mode), *GOOD]
        )
        assert response.json()["error"]["code"] in (-32601, -32602)
        assert no_store(response)
    listed = await mcp.post(
        message("tools/list", mode=mode),
        [*protocol_headers("tools/list", mode=mode), *GOOD, ("Mcp-Session-Id", "x" * 32)],
    )
    assert len(listed.json()["result"]["tools"]) == 3
    assert "mcp-session-id" not in listed.headers
    assert mcp.asked == []


async def test_the_handshake_gives_no_session(mcp: Mcp) -> None:
    params = {
        "protocolVersion": LEGACY,
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    }
    response = await mcp.post(
        message("initialize", params, LEGACY), [*protocol_headers("x", mode=LEGACY), *GOOD]
    )
    result = response.json()["result"]
    assert result["serverInfo"] == {"name": "the-brain", "version": "1"}
    assert list(result["capabilities"]) == ["tools"]
    assert "untrusted" in result["instructions"]
    assert no_store(response)
    assert "mcp-session-id" not in response.headers
    noted = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    accepted = await mcp.post(noted, [*protocol_headers("x", mode=LEGACY), *GOOD])
    assert (accepted.status_code, accepted.content) == (202, b"")
    assert no_store(accepted)
    assert mcp.asked == []


async def test_the_health_routes_answer_as_the_read_api(mcp: Mcp) -> None:
    """Without a token, and with ``no-store`` here too."""
    for path in ("/healthz", "/readyz"):
        here = await ask(mcp, "GET", path, headers=[], content=b"")
        there = await mcp.direct(path, [])
        assert (here.status_code, here.content) == (there.status_code, there.content)
        assert here.json()["status"] == "ok"
        assert no_store(here)


# --- the edge alone, by ASGI messages -------------------------------------------------------------


def scope(**changes: Any) -> Scope:
    return {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(b"authorization", b"Bearer abc")],
        **changes,
    }


async def through(app: Any, messages: list[Message], **changes: Any) -> list[Message]:
    given = iter(messages)
    sent: list[Message] = []

    async def receive() -> Message:
        return next(given)

    async def send(message: Message) -> None:
        sent.append(message)

    await app(scope(**changes), receive, send)
    return sent


async def never(scope: Scope, receive: Receive, send: Send) -> None:
    raise AssertionError("asked")


def part(body: bytes, more: bool) -> Message:
    return {"type": "http.request", "body": body, "more_body": more}


async def test_the_bound_holds_for_a_body_in_parts() -> None:
    """No declared length is needed, and nothing is read once the bound is passed."""
    seen: list[bytes] = []

    async def tools(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append((await receive())["body"])

    app = edge.Edge(tools, never)
    half = b"x" * (edge.MAX_BODY_BYTES // 2)
    await through(app, [part(half, True), part(half, True), part(b"", False)])
    assert seen == [half * 2]
    sent = await through(app, [part(half, True), part(half + b"x", True)])
    assert (sent[0]["status"], len(seen)) == (413, 1)


async def test_a_client_that_leaves_during_its_body_is_not_answered() -> None:
    app = edge.Edge(never, never)
    gone = {"type": "http.disconnect"}
    assert await through(app, [part(b"{", True), gone]) == []
    assert await through(app, [], type="websocket") == []


async def test_an_exception_ends_at_the_edge(caplog: pytest.LogCaptureFixture) -> None:
    """9: the fixed 503, and the class name alone in the log."""

    async def raising(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("LEAK-CANARY")

    for app, changes in (
        (edge.Edge(raising, never), {}),
        (edge.Edge(never, raising), {"method": "GET", "path": "/healthz"}),
    ):
        sent = await through(app, [part(b"{}", False)], **changes)
        assert sent[0]["status"] == 503
        assert (b"cache-control", b"no-store") in sent[0]["headers"]
        assert sent[1]["body"] == b'{"detail":"unavailable"}'
    assert [record.__dict__["fields"] for record in caplog.records] == [
        {"error": "RuntimeError"}
    ] * 2
    assert "LEAK-CANARY" not in caplog.text


async def test_the_sdks_cache_control_is_replaced() -> None:
    async def tools(scope: Scope, receive: Receive, send: Send) -> None:
        headers = [(b"Cache-Control", b"public"), (b"cache-control", b"no-cache"), (b"x", b"y")]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b"{}"})

    sent = await through(edge.Edge(tools, never), [part(b"{}", False)])
    assert sent[0]["headers"] == [(b"x", b"y"), (b"cache-control", b"no-store")]


async def test_a_noted_refusal_takes_the_place_of_the_whole_answer() -> None:
    """3: nothing of the SDK's own answer follows the refusal, in however many parts it comes."""

    async def tools(scope: Scope, receive: Receive, send: Send) -> None:
        asgi_edge.refuse_request(scope, 401)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"x", b"y")]})
        await send({"type": "http.response.body", "body": b"LEAK-", "more_body": True})
        await send({"type": "http.response.body", "body": b"CANARY"})

    start, body = await through(edge.Edge(tools, never), [part(b"{}", False)])
    assert (start["status"], body["body"]) == (401, UNAUTHORIZED_BODY)
    assert (b"x", b"y") not in start["headers"]


async def test_an_app_that_raises_after_its_answer_has_started_gets_no_second_one() -> None:
    """``docs/work/M13-15.md`` criterion 9. What had gone out stays the only answer."""
    sent: list[Message] = []

    async def breaks(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("synthetic")

    async def receive() -> Message:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    headers = [(b"authorization", b"Bearer abc")]
    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": headers}
    await edge.Edge(breaks, breaks)(scope, receive, send)
    assert [(each["type"], each.get("status")) for each in sent] == [("http.response.start", 200)]
