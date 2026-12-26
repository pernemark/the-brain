"""Bodies over 2 KiB take turns before the SDK parses them, four at once, and what is around the
arguments of a tool has a bound (``docs/work/M13-34.md`` criteria 2 to 5, at the readers' server;
``docs/work/M13-37.md`` criteria 1 to 3). The real app and SDK, no database: a call waits in the
authenticator of the read API. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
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
from brain.core.identity import Caller
from brain.core.text_policy import MAX_STORED_KEY_BYTES
from brain.extraction.anchor_calc import escape_sheet
from brain.extraction.anchors import MAX_COLUMN, MAX_ROW, MAX_SHEET_NAME
from brain.mcp import edge, server
from brain.mcp.edge import (
    MAX_BODY_BYTES,
    MAX_ENVELOPE_BYTES,
    SMALL_BODY_BYTES,
    TURNS_AT_ONCE,
)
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

FOUR = "abcd"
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
    monkeypatch.setattr(edge, "LONGEST_WAIT", 30.0)  # for a slow machine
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
    for _ in range(100):
        await asyncio.sleep(0)


@asynccontextmanager
async def all_are_held(mcp: Mcp) -> AsyncIterator[large_support.Sdk]:
    """Every turn is taken, by ``a`` to ``d``, until the end or until their gates are opened."""
    sdk = sdk_of(mcp)
    sdk.hold(*FOUR)
    tasks = [asyncio.create_task(listed(mcp, name)) for name in FOUR]
    await until(lambda: "".join(sdk.begun) == FOUR)
    try:
        yield sdk
    finally:
        for name in FOUR:
            sdk.gates[name].set()
        await asyncio.gather(*tasks)


async def every_turn_is_back(mcp: Mcp) -> None:
    async with all_are_held(mcp):
        pass


def waiting(mcp: Mcp) -> int:
    return len(edge_of(mcp)._line._line._waiters or ())


# --- four at a time -------------------------------------------------------------------------------


async def test_four_are_parsed_at_a_time_and_nobody_else_waits(mcp: Mcp) -> None:
    assert len(FOUR) == TURNS_AT_ONCE
    async with all_are_held(mcp) as sdk:
        sdk.hold("e", "f", "g")
        tasks = []
        for number, name in enumerate("efg", 1):
            tasks.append(asyncio.create_task(listed(mcp, name)))
            await until(lambda number=number: waiting(mcp) == number)
        await settled()
        assert "".join(sdk.begun) == "abcd"
        small = await mcp.post(message("tools/list"), [*protocol_headers("tools/list"), *GOOD])
        assert small.status_code == 200
        called = await mcp.raw_call("search", {"query": "x"}, GOOD)
        assert called.status_code == 401  # the read API was asked
        for path in ("/healthz", "/readyz"):
            async with mcp.http() as http:
                assert (await http.get(path)).status_code == 200
        assert "".join(sdk.begun) == "abcd"
        for name, begun in (("c", "abcde"), ("a", "abcdef"), ("e", "abcdefg"), ("b", "abcdefg")):
            sdk.gates[name].set()
            await until(lambda begun=begun: "".join(sdk.begun) == begun)
            await settled()
            assert "".join(sdk.begun) == begun
        for name in "fg":
            sdk.gates[name].set()
        await asyncio.gather(*tasks)


async def test_at_most_four_are_given_to_the_sdk_in_one_round_of_the_event_loop(mcp: Mcp) -> None:
    """In this protocol version nothing is awaited from the beginning of a turn to its end."""
    given: Counter[int] = Counter()
    rounds = 0
    edge = edge_of(mcp)
    real = edge._tools

    async def noted(scope: Scope, receive: Receive, send: Send) -> None:
        given[rounds] += 1
        await real(scope, receive, send)

    edge._tools = noted
    tasks = [asyncio.create_task(listed(mcp)) for _ in range(40)]
    while not all(each.done() for each in tasks):
        rounds += 1
        await asyncio.sleep(0)
    await asyncio.gather(*tasks)
    assert given.total() == 40
    assert max(given.values()) == TURNS_AT_ONCE


async def test_a_turn_is_over_before_the_read_api_is_asked(mcp: Mcp, mode: str) -> None:
    """Else a reader would wait for what the others read."""
    call = {"asset": ASSET, "revision": "x" * SMALL_BODY_BYTES}
    held = [("Authorization", "Bearer held")]
    wait = [asyncio.create_task(mcp.raw_call("read", call, held, mode=mode)) for _ in FOUR]
    await until(lambda: mcp.authenticator.calls == len(FOUR))
    assert (await mcp.raw_call("read", call, GOOD, mode=mode)).status_code == 401
    assert mcp.authenticator.calls == len(FOUR) + 1
    assert not any(each.done() for each in wait)
    fake: Any = mcp.fake
    fake.gate.set()
    assert [each.status_code for each in await asyncio.gather(*wait)] == [401] * len(FOUR)


async def test_the_list_that_the_sdk_asks_for_inside_a_call_does_not_end_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the test of this name in ``tests/operations/test_mcp_large_bodies.py``."""
    real, gate = server._Tools.listed, asyncio.Event()
    at_work = 0

    async def held(tools: Any, ctx: Any, params: Any) -> Any:
        nonlocal at_work
        found = await real(tools, ctx, params)
        if not gate.is_set():
            at_work += 1
            await gate.wait()
        return found

    monkeypatch.setattr(server._Tools, "listed", held)
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    async with mcp_over(create_app(Settings(), {}, authenticator=counting), fake, counting) as mcp:
        edge_of(mcp)._tools.__self__.app.get_tool_input_schema = None
        sdk = sdk_of(mcp)
        calls = [
            asyncio.create_task(mcp.raw_call("search", {**large_call(), "name": name}, GOOD))
            for name in FOUR
        ]
        await until(lambda: at_work == len(FOUR))
        fifth = asyncio.create_task(listed(mcp, "e"))
        await until(lambda: waiting(mcp) == 1)
        await settled()
        assert "".join(sdk.begun) == "abcd"
        gate.set()
        for call in calls:
            assert (await call).status_code == 200  # a field that the tool does not know
        await fifth
        assert "".join(sdk.begun) == "abcde"


@pytest.mark.parametrize("kind", ENDS)
async def test_each_end_gives_the_turn_back(
    mcp: Mcp, kind: Callable[[str, int], tuple[bytes, Headers]], mode: str
) -> None:
    body, headers = kind(mode, SMALL_BODY_BYTES)
    response = await mcp.post(body, [*headers, *GOOD])
    assert response.status_code < 500, response.text
    await every_turn_is_back(mcp)


async def test_an_app_that_raises_gives_the_turn_back(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def breaks(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("synthetic")

    with monkeypatch.context() as patched:
        patched.setattr(edge_of(mcp), "_tools", breaks)
        assert (await ask(mcp, large_support.large(SMALL_BODY_BYTES + 1))).status_code == 503
    await every_turn_is_back(mcp)


async def post(url: str, name: str, mode: str) -> None:
    """A large request for the list over a connection of its own, which a cancel ends."""
    headers = [*protocol_headers("tools/list", mode=mode), *GOOD]
    body = large_support.large(SMALL_BODY_BYTES + 1, name, mode)
    async with httpx.AsyncClient(base_url=url) as http:
        await http.post("/mcp", content=body, headers=headers)


async def test_a_client_that_leaves_at_work_gives_the_turn_back(mcp: Mcp, mode: str) -> None:
    """Over a socket."""
    sdk = sdk_of(mcp)
    sdk.hold("leaves")
    async with listening(mcp.app) as url:
        leaves = asyncio.create_task(post(url, "leaves", mode))
        try:
            await until(lambda: sdk.begun == ["leaves"])
            leaves.cancel()
            await asyncio.wait([leaves])
        finally:
            sdk.gates["leaves"].set()  # the listener waits for it
        await every_turn_is_back(mcp)


async def test_a_client_that_leaves_while_it_waits_is_out_of_the_line(mcp: Mcp, mode: str) -> None:
    """Over sockets, before a turn comes free. Its body is not parsed, and the one behind begins
    with the next free turn."""
    async with listening(mcp.app) as url, all_are_held(mcp) as sdk:
        leave = []
        for number in range(1, 21):
            leave.append(asyncio.create_task(post(url, "leaves", mode)))
            await until(lambda number=number: waiting(mcp) == number)
        behind = asyncio.create_task(listed(mcp, "behind", mode))
        await until(lambda: waiting(mcp) == len(leave) + 1)
        for each in leave:
            each.cancel()
        await until(lambda: waiting(mcp) == 1)
        assert "".join(sdk.begun) == FOUR
        sdk.gates["b"].set()
        await behind
        assert sdk.begun == [*FOUR, "behind"]
    await every_turn_is_back(mcp)


async def test_one_that_leaves_with_a_byte_behind_its_body_is_out_of_the_line(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """The byte comes while the body waits. The server stops reading then, until it is asked
    again."""
    stopped = large_support.stopped_reading(monkeypatch)
    headers = [*protocol_headers("tools/list", mode=mode), *GOOD]
    body = large_support.large(SMALL_BODY_BYTES + 1, "leaves", mode)
    async with listening(mcp.app) as url, all_are_held(mcp) as sdk:
        clients = [await large_support.connected(url, body, headers) for _ in range(20)]
        await until(lambda: waiting(mcp) == len(clients))
        await large_support.leave_with_a_byte(clients, stopped)
        await until(lambda: waiting(mcp) == 0)
        assert "".join(sdk.begun) == FOUR
    await every_turn_is_back(mcp)


@pytest.mark.parametrize("late", range(13))
async def test_the_question_whether_the_client_is_there_loses_nothing(mcp: Mcp, late: int) -> None:
    """No look when the turn has come: only a word that is there by then is heard."""
    headers = [*protocol_headers("tools/list"), *GOOD]
    given = await large_support.nothing_is_lost(
        mcp.app, edge_of(mcp), headers, SMALL_BODY_BYTES, late
    )
    assert given == (late > 0)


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
    await every_turn_is_back(mcp)
    assert not task.done()
    task.cancel()
    await asyncio.wait([task])


async def test_one_that_waits_too_long_is_refused_and_nothing_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    async with mcp_over(create_app(Settings(), {}, authenticator=counting), fake, counting) as mcp:
        line = edge_of(mcp)._line
        assert line._longest == edge.LONGEST_WAIT == 10
        async with all_are_held(mcp) as sdk:
            monkeypatch.setattr(line, "_longest", 0.05)
            response = await mcp.raw_call("search", large_call(), GOOD)
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
            assert response.headers.get_list("cache-control") == ["no-store"]
            assert (sdk.asked, mcp.asked, counting.calls) == (len(FOUR), [], 0)
            monkeypatch.undo()
        await every_turn_is_back(mcp)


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
