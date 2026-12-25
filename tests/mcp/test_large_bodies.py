"""Bodies over 2 KiB take turns before the SDK parses them, and what is around the arguments of a
tool has a bound (``docs/work/M13-34.md`` criteria 2 to 5, at the readers' server). The real app and
SDK, no database: a call waits in the authenticator of the read API. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
from mcp.server import runner
from starlette.types import Message, Receive, Scope, Send

from brain.api import read_query_policy, related_query_policy, search_query_policy
from brain.api.app import create_app
from brain.api.run_headers import MAX_RUN_SOURCES, run_scope
from brain.config import Settings
from brain.core.body_turns import LOOK_ROUNDS
from brain.core.identity import Caller
from brain.core.text_policy import MAX_STORED_KEY_BYTES
from brain.extraction.anchor_calc import escape_sheet
from brain.extraction.anchors import MAX_COLUMN, MAX_ROW, MAX_SHEET_NAME
from brain.mcp import edge, server
from brain.mcp.edge import MAX_BODY_BYTES, MAX_ENVELOPE_BYTES, SMALL_BODY_BYTES
from brain.mcp.tool_args_policy import api_call
from brain.relationships.vocabulary_policy import PREDICATES
from brain.search.document_query_policy import MAX_QUERY_CHARS
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.run_support import UNAVAILABLE_BODY, CountingAuthenticator
from tests.mcp import large_support
from tests.mcp.large_support import AROUND, ENDS, of_envelope
from tests.mcp.support import (
    MODERN,
    Headers,
    Mcp,
    Told,
    listening,
    mcp_over,
    message,
    protocol_headers,
    until,
)
from tests.mcp.test_limits_and_failures import said

pytestmark = pytest.mark.anyio

CANARY = "LEAKCANARYM1334"
ASSET = "0b0b0b0b-1111-4222-8333-444444444444"
GOOD: Headers = [("Authorization", "Bearer abc")]
TOO_LARGE = b'{"detail":"too_large"}'
REFUSED = Told("invalid_request", True)


class Holding(FakeAuthenticator):
    """It holds a token that says so until it is let go. It knows no token."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()

    async def authenticate(self, credentials: str) -> Caller:
        if credentials == "held":
            await self.gate.wait()
        return await super().authenticate(credentials)


@pytest.fixture
async def mcp(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Mcp]:
    monkeypatch.setattr(edge, "LONGEST_WAIT", 120.0)  # for a slow machine
    fake = Holding()
    counting = CountingAuthenticator(fake)

    async def ready() -> bool:
        return True

    api = create_app(Settings(), {"synthetic": ready}, authenticator=counting)
    async with mcp_over(api, fake, counting) as made:
        yield made


def sdk_of(mcp: Mcp) -> large_support.Sdk:
    return large_support.Sdk(edge_of(mcp), SMALL_BODY_BYTES)


def edge_of(mcp: Mcp) -> Any:
    found: Any = mcp.app.default
    assert type(found) is edge.Edge
    return found


async def ask(mcp: Mcp, body: bytes, mode: str = MODERN) -> httpx.Response:
    return await mcp.post(body, [*protocol_headers("tools/list", mode=mode), *GOOD])


async def listed(mcp: Mcp, name: str = "", mode: str = MODERN) -> None:
    """A large request for the list, answered."""
    response = await ask(mcp, large_support.large(SMALL_BODY_BYTES + 1, name, mode), mode)
    assert (response.status_code, "tools" in response.json()["result"]) == (200, True)


def large_call() -> dict[str, Any]:
    return {"query": "x" * SMALL_BODY_BYTES}


async def settled() -> None:
    for _ in range(10 * LOOK_ROUNDS):
        await asyncio.sleep(0)


# --- one at a time --------------------------------------------------------------------------------


async def test_one_is_parsed_at_a_time_and_nobody_else_waits(mcp: Mcp) -> None:
    sdk = sdk_of(mcp)
    sdk.hold("a", "b", "c")
    tasks = []
    for name in "abc":
        tasks.append(asyncio.create_task(listed(mcp, name)))
        await settled()
    assert sdk.begun == ["a"]
    small = await mcp.post(message("tools/list"), [*protocol_headers("tools/list"), *GOOD])
    assert small.status_code == 200
    assert (await mcp.raw_call("search", {"query": "x"}, GOOD)).status_code == 401  # it was asked
    for path in ("/healthz", "/readyz"):
        async with mcp.http() as http:
            assert (await http.get(path)).status_code == 200
    assert sdk.begun == ["a"]
    for name, begun in (("a", "ab"), ("b", "abc"), ("c", "abc")):
        sdk.gates[name].set()
        await until(lambda begun=begun: "".join(sdk.begun) == begun)
        await settled()
        assert "".join(sdk.begun) == begun
    await asyncio.gather(*tasks)


async def test_a_turn_is_over_before_the_read_api_is_asked(mcp: Mcp, mode: str) -> None:
    """Else a reader would wait for what the others read."""
    call = {"asset": ASSET, "revision": "x" * SMALL_BODY_BYTES}
    held = [("Authorization", "Bearer held")]
    waits = asyncio.create_task(mcp.raw_call("read", call, held, mode=mode))
    await until(lambda: mcp.authenticator.calls == 1)
    assert (await mcp.raw_call("read", call, GOOD, mode=mode)).status_code == 401
    assert mcp.authenticator.calls == 2
    assert not waits.done()
    fake: Any = mcp.fake
    fake.gate.set()
    assert (await waits).status_code == 401


async def test_the_list_that_the_sdk_asks_for_inside_a_call_does_not_end_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the test of this name in ``tests/operations/test_mcp_large_bodies.py``."""
    real, at_work, gate = server._Tools.listed, asyncio.Event(), asyncio.Event()

    async def held(tools: Any, ctx: Any, params: Any) -> Any:
        found = await real(tools, ctx, params)
        if not gate.is_set():
            at_work.set()
            await gate.wait()
        return found

    monkeypatch.setattr(server._Tools, "listed", held)
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    async with mcp_over(create_app(Settings(), {}, authenticator=counting), fake, counting) as mcp:
        edge_of(mcp)._tools.__self__.app.get_tool_input_schema = None
        sdk = sdk_of(mcp)
        call = asyncio.create_task(mcp.raw_call("search", {**large_call(), "name": "a"}, GOOD))
        await at_work.wait()
        second = asyncio.create_task(listed(mcp, "b"))
        await settled()
        assert sdk.begun == ["a"]
        gate.set()
        assert (await call).status_code == 200  # a field that the tool does not know
        await second
        assert sdk.begun == ["a", "b"]


@pytest.mark.parametrize("kind", ENDS)
async def test_each_end_gives_the_turn_back(
    mcp: Mcp, kind: Callable[[str, int], tuple[bytes, Headers]], mode: str
) -> None:
    body, headers = kind(mode, SMALL_BODY_BYTES)
    for _ in range(3):
        response = await mcp.post(body, [*headers, *GOOD])
        assert response.status_code < 500, response.text
    await asyncio.gather(*(listed(mcp) for _ in range(5)))


async def test_an_app_that_raises_gives_the_turn_back(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def breaks(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("synthetic")

    with monkeypatch.context() as patched:
        patched.setattr(edge_of(mcp), "_tools", breaks)
        for _ in range(3):
            assert (await ask(mcp, large_support.large(SMALL_BODY_BYTES + 1))).status_code == 503
    await listed(mcp)


@pytest.mark.parametrize("where", ["at work", "while it waits"])
async def test_a_client_that_leaves_gives_the_turn_back(mcp: Mcp, where: str, mode: str) -> None:
    """Over a socket. The body of one that left while it waited is not parsed."""
    sdk = sdk_of(mcp)
    sdk.hold("a")
    headers = [*protocol_headers("tools/list", mode=mode), *GOOD]
    async with listening(mcp.app) as url:

        async def post(name: str) -> None:
            body = large_support.large(SMALL_BODY_BYTES + 1, name, mode)
            async with httpx.AsyncClient(base_url=url) as http:
                await http.post("/mcp", content=body, headers=headers)

        first = asyncio.create_task(post("a"))
        await until(lambda: sdk.begun == ["a"])
        leaves = first
        try:
            if where == "while it waits":
                leaves = asyncio.create_task(post("b"))
                await until(lambda: len(edge_of(mcp)._line._line._waiters or ()) == 1)
            leaves.cancel()
            await asyncio.wait([leaves])
        finally:
            sdk.gates["a"].set()  # the listener waits for it
        await listed(mcp, "c", mode)
        assert sdk.begun == ["a", "c"]
        await asyncio.wait([first])


@pytest.mark.parametrize("late", range(LOOK_ROUNDS + 3))
async def test_a_look_at_the_client_loses_nothing(mcp: Mcp, late: int) -> None:
    headers = [*protocol_headers("tools/list"), *GOOD]
    given = await large_support.nothing_is_lost(
        mcp.app, edge_of(mcp), headers, SMALL_BODY_BYTES, late
    )
    assert given or late < LOOK_ROUNDS
    assert not given or late > 0


async def test_a_client_that_reads_nothing_keeps_no_turn(mcp: Mcp) -> None:
    """The server waits inside ``send`` with the beginning of its answer."""
    stuck = asyncio.Event()
    left: list[Message] = [
        {
            "type": "http.request",
            "body": large_support.large(SMALL_BODY_BYTES + 1),
            "more_body": False,
        }
    ]

    async def receive() -> Message:
        if left:
            return left.pop()
        await asyncio.Event().wait()
        raise AssertionError

    async def send(told: Message) -> None:
        assert told["type"] == "http.response.start"
        stuck.set()
        await asyncio.Event().wait()

    headers = [*protocol_headers("tools/list"), *GOOD]
    scope = {
        **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST"},
        **{"scheme": "http", "path": "/mcp", "raw_path": b"/mcp", "query_string": b""},
        **{"root_path": "", "client": ("198.51.100.7", 1), "server": ("test", 80)},
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers],
    }
    task = asyncio.create_task(mcp.app(scope, receive, send))
    await stuck.wait()
    await listed(mcp)
    assert not task.done()
    task.cancel()
    await asyncio.wait([task])


async def test_one_that_waits_too_long_is_refused_and_nothing_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert edge.LONGEST_WAIT == 10
    monkeypatch.setattr(edge, "LONGEST_WAIT", 0.05)
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    async with mcp_over(create_app(Settings(), {}, authenticator=counting), fake, counting) as mcp:
        sdk = sdk_of(mcp)
        sdk.hold("a")
        first = asyncio.create_task(listed(mcp, "a"))
        await until(lambda: sdk.begun == ["a"])
        response = await mcp.raw_call("search", large_call(), GOOD)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert response.headers.get_list("cache-control") == ["no-store"]
        assert (sdk.asked, mcp.asked, counting.calls) == (1, [], 0)
        sdk.gates["a"].set()
        await first


# --- the bounds -----------------------------------------------------------------------------------


async def test_over_2_kib_a_body_takes_a_turn(mcp: Mcp) -> None:
    taken: list[int] = []
    line = edge_of(mcp)._line
    real = line.turn

    def noted() -> Any:
        taken.append(1)
        return real()

    line.turn = noted
    for size, wanted in ((2 * 1024, 0), (2 * 1024 + 1, 1)):
        taken.clear()
        assert (await ask(mcp, large_support.large(size))).status_code == 200
        assert len(taken) == wanted


async def test_a_body_is_at_most_16_kib(mcp: Mcp, mode: str) -> None:
    sdk = sdk_of(mcp)
    assert (await ask(mcp, large_support.large(16 * 1024, mode=mode), mode)).status_code == 200
    response = await ask(mcp, large_support.large(16 * 1024 + 1, mode=mode), mode)
    assert (response.status_code, response.content, sdk.asked) == (413, TOO_LARGE, 1)


@pytest.mark.parametrize("where", AROUND)
@pytest.mark.parametrize("fill", [0, 10 * 1024], ids=["small", "large"])
async def test_what_is_not_the_arguments_is_at_most_4_kib(
    mcp: Mcp, where: Callable[[dict[str, Any], str], bytes], fill: int, mode: str
) -> None:
    sdk = sdk_of(mcp)
    assert (await ask(mcp, of_envelope(where, 4 * 1024, fill, mode), mode)).is_success
    assert sdk.asked == 1
    response = await ask(mcp, of_envelope(where, 4 * 1024 + 1, fill, mode), mode)
    assert (response.status_code, response.content) == (413, TOO_LARGE)
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert sdk.asked == 1
    await listed(mcp)


@pytest.mark.parametrize("size", [1, MAX_ENVELOPE_BYTES, MAX_BODY_BYTES - 10])
async def test_what_is_no_message_gets_the_answer_of_the_sdk(
    mcp: Mcp, size: int, mode: str
) -> None:
    for body, wanted in (
        (json.dumps(["x" * size]), -32600),
        (json.dumps("x" * size), -32600),
        ("{" + "x" * size, -32700),
    ):
        response = await ask(mcp, body.encode(), mode)
        assert (response.status_code, response.json()["error"]["code"]) == (400, wanted)


async def test_the_sdk_validates_a_call_once_and_asks_for_no_list(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each validation walks what is around the arguments."""
    seen: list[str] = []
    methods: Any = vars(runner)["_methods"]
    real, handler = methods.validate_client_request, server._Tools.listed

    def validated(method: str, *more: Any, **keys: Any) -> None:
        seen.append(method)
        real(method, *more, **keys)

    async def asks(*given: Any) -> Any:
        seen.append("the handler of the list")
        return await handler(*given)

    monkeypatch.setattr(methods, "validate_client_request", validated)
    monkeypatch.setattr(server._Tools, "listed", asks)
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    async with mcp_over(create_app(Settings(), {}, authenticator=counting), fake, counting) as mcp:
        assert await mcp.call("search", {"q": 1}, GOOD, mode=mode) == REFUSED
        assert seen == ["tools/call"]


async def test_the_name_of_an_unknown_tool_is_in_no_record(
    mcp: Mcp, mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    """With arguments, since the SDK asks for the schema of the tool only then."""
    caplog.set_level(logging.DEBUG)
    for name in (f"{CANARY}tool", "__class__"):
        told = await mcp.call(name, {"a": CANARY}, GOOD, mode=mode)
        assert told == Told("unknown_tool", True)
    logged = said(caplog)
    assert CANARY not in logged
    assert "Traceback" not in logged


# --- the longest call -----------------------------------------------------------------------------

SOURCES = [str(UUID(int=(1 << 127) + number)) for number in range(MAX_RUN_SOURCES)]
CELLS = f"!XFD{MAX_ROW - 1}:XFD{MAX_ROW}"
LONGEST: dict[str, tuple[Any, dict[str, Any], str]] = {
    # each with the longest text that its route takes, and the argument that has it
    "search": (
        search_query_policy,
        {"query": "\U0001f9e0" * MAX_QUERY_CHARS, "limit": search_query_policy.MAX_LIMIT},
        "query",
    ),
    "read": (
        read_query_policy,
        {
            "asset": ASSET,
            "revision": '"' * MAX_STORED_KEY_BYTES,  # as JSON two bytes each
            "range": f"sheet={escape_sheet(chr(0x1F9E0) * MAX_SHEET_NAME)}{CELLS}",
            "start": 10**18 - 1,
            "limit": read_query_policy.MAX_LIMIT,
        },
        "revision",
    ),
    "related": (
        related_query_policy,
        {
            "asset": ASSET,
            "types": sorted(PREDICATES),
            "depth": related_query_policy.MAX_DEPTH,
            "limit": related_query_policy.MAX_LIMIT,
        },
        "",
    ),
}


@pytest.mark.parametrize("tool", LONGEST)
async def test_the_longest_call_that_a_route_accepts_fits(mcp: Mcp, tool: str, mode: str) -> None:
    """As UTF-8, with 100 sources and an ordinary envelope. For ``related`` with each predicate
    once: its route takes one again and again without a bound."""
    assert MAX_COLUMN == 16_384  # XFD
    policy, arguments, longest = LONGEST[tool]
    whole = {**arguments, "sources": SOURCES}
    call = api_call(tool, whole, [])
    policy.parse(call.query)
    assert call.sources is not None
    assert len(run_scope([call.sources]) or ()) == MAX_RUN_SOURCES
    if longest:
        more = {**whole, longest: whole[longest] + whole[longest][-1]}
        with pytest.raises(policy.InvalidQuery):
            policy.parse(api_call(tool, more, []).query)
    made = message("tools/call", {"name": tool, "arguments": whole}, mode)
    body = json.dumps(made, ensure_ascii=False).encode()
    assert len(body) <= MAX_BODY_BYTES
    response = await mcp.post(body, [*protocol_headers("tools/call", tool, mode), *GOOD])
    assert response.status_code == 401  # of the read API, which was asked
    assert len(mcp.asked) == 1
