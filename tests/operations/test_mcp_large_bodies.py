"""Large bodies to the operator MCP endpoint take turns before the SDK parses them
(``docs/work/M13-34.md`` criteria 2, 3 and 4). The real app and SDK, real PostgreSQL, barriers and
a made-up clock. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import httpx
import pytest
from mcp.server import runner
from starlette.types import Message, Receive, Scope, Send

from brain.core import body_turns
from brain.core.http_reads import HEAD_BYTES, ReadsOnDemand
from brain.operations import mcp_edge, mcp_server
from brain.operations.console_body_policy import MAX_WALKED_BYTES
from brain.operations.mcp_edge import (
    LARGE_AT_ONCE,
    LOOK_ROUNDS,
    MAX_ENVELOPE_BYTES,
    SMALL_BODY_BYTES,
)
from brain.operations.mcp_turns import LONGEST_PAUSE, Turns
from tests.mcp import large_support
from tests.mcp.large_support import AROUND, ENDS, of_envelope
from tests.mcp.support import MODERN, MODES, Headers, listening, message, protocol_headers
from tests.mcp.support import until as until_true
from tests.mcp.test_limits_and_failures import said
from tests.operations.console_write_support import Bench, until
from tests.operations.mcp_support import Server, identities, serving
from tests.operations.mcp_write_support import code, doors
from tests.operations.support import UNAVAILABLE_BODY, AConn
from tests.operations.test_mcp_edge import asked
from tests.operations.test_mcp_turns import of_size
from tests.operations.unconfirmed_support import until_a_lock

pytestmark = pytest.mark.anyio

LISTED = protocol_headers("tools/list")
CANARY = "LEAKCANARYM1334"
TOO_LARGE = b'{"detail":"too_large"}'
MCP_PORT = {"http": ReadsOnDemand, "h11_max_incomplete_event_size": HEAD_BYTES}
"""What the port of the operator MCP server is served with, but for its bound of connections."""


@pytest.fixture(params=MODES, ids=["modern", "legacy"])
def mode(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def patient(url: str) -> AbstractAsyncContextManager[Server]:
    """The app, started. No large body waits too long for its turn on a slow machine."""
    return serving(url, operator_timeout_seconds=30)


async def settled() -> None:
    for _ in range(10 * LOOK_ROUNDS):
        await asyncio.sleep(0)


def edge_of(server: Server) -> Any:
    edge: Any = server.app.router.routes[-1].app
    assert type(edge) is mcp_edge.Edge
    return edge


def sdk_of(server: Server) -> large_support.Sdk:
    return large_support.Sdk(edge_of(server), SMALL_BODY_BYTES)


def large(name: str = "", size: int = SMALL_BODY_BYTES + 1, mode: str = MODERN) -> bytes:
    return large_support.large(size, name, mode)


class Clock:
    """The clock of the edge's turns, which only the test and the pauses move. A pause ends when the
    test says so."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.pauses: list[float] = []
        self._over = asyncio.Event()
        monkeypatch.setattr(mcp_edge, "Turns", self._turns)

    def _turns(self, longest: float) -> Turns:
        return Turns(longest, lambda: self.now, self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.pauses.append(round(seconds, 6))
        await self._over.wait()
        self._over.clear()
        self.now += seconds

    def go_on(self) -> None:
        self._over.set()


async def ask(server: Server, body: bytes, mode: str = MODERN) -> httpx.Response:
    return await server.post(body, [*protocol_headers("tools/list", mode=mode), *server.bearer()])


async def listed(server: Server, name: str = "", mode: str = MODERN) -> None:
    """A large request for the list, answered."""
    response = await ask(server, large(name, mode=mode), mode)
    assert (response.status_code, "tools" in response.json()["result"]) == (200, True)


# --- criterion 2: one at a time, and who does not wait --------------------------------------------


async def test_one_is_parsed_at_a_time_and_nobody_else_waits(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    async with doors(bench) as both:
        first, second = await both.bench.add("first"), await both.bench.add("second")
        await bench.conn.execute("UPDATE sources SET enabled = true")
        sdk = sdk_of(both.server)
        sdk.hold("a", "b", "c")
        tasks = []
        for name in "abc":
            tasks.append(asyncio.create_task(listed(both.server, name)))
            await until(lambda: edge_of(both.server)._large == len(tasks))
            await settled()
        assert sdk.begun == ["a"]

        # The stop, the list, a small call; and the page.
        assert (await both.one("disable_source", first))["source"]["state"] == "draft"
        assert (await both.server.raw("tools/list")).status_code == 200
        assert not (await both.call("list_sources")).error
        assert (await both.bench.post(second, "disable"))["source"]["state"] == "draft"
        assert len((await both.bench.ok("GET", ""))["sources"]) == 2
        assert await bench.rows("SELECT DISTINCT enabled FROM sources") == [(False,)]
        assert (sdk.begun, clock.pauses) == (["a"], [])

        clock.now += 0.25  # as long as the first one takes
        sdk.gates["a"].set()
        await tasks[0]
        await until(lambda: clock.pauses == [0.25])
        await settled()
        assert sdk.begun == ["a"]
        clock.go_on()
        await until(lambda: len(sdk.begun) == 2)
        await settled()
        assert sdk.begun == ["a", "b"]

        clock.now += 7.0
        sdk.gates["b"].set()
        await tasks[1]
        await until(lambda: clock.pauses == [0.25, LONGEST_PAUSE])
        clock.go_on()
        await until(lambda: sdk.begun == ["a", "b", "c"])
        sdk.gates["c"].set()
        await tasks[2]


# --- criterion 3: the end of a turn ---------------------------------------------------------------


async def test_a_call_that_waits_in_its_route_holds_no_turn_of_the_edge(
    bench: Bench, mode: str
) -> None:
    """From the beginning of the handler on it is one of the calls: nobody holds both turns."""
    async with doors(bench) as both:
        source = await both.add("held", {"a": 1})
        sdk = sdk_of(both.server)
        async with await bench.connection() as other, other.transaction():
            await other.execute("SELECT 1 FROM sources WHERE name = 'held' FOR UPDATE")
            config = {"a": "x" * SMALL_BODY_BYTES}
            arguments = {"source": source["id"], **bench.edit_by_a_client(source, config)}
            editing = asyncio.create_task(both.call("edit_source", mode=mode, **arguments))
            await until_a_lock(bench.conn)
            waits = asyncio.create_task(
                both.call("check_source", mode=mode, **bench.definition("b", config))
            )
            await until(lambda: len(sdk.begun) == 2)  # parsed, and now it waits among the calls
            await listed(both.server, "c", mode)
            assert sdk.begun[1:] == ["b", "c"]
            assert not editing.done()
            assert not waits.done()
        assert not (await editing).error
        assert not (await waits).error


async def test_the_list_that_the_sdk_asks_for_inside_a_call_does_not_end_the_turn(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK runs the handler of the list before its last validation of a call, where it is not
    given the schema of a tool by its name. Here that is taken away."""
    real, at_work, gate = mcp_server._Tools.listed, asyncio.Event(), asyncio.Event()

    async def held(tools: Any, ctx: Any, params: Any) -> Any:
        found = await real(tools, ctx, params)
        if not gate.is_set():
            at_work.set()
            await gate.wait()
        return found

    monkeypatch.setattr(mcp_server._Tools, "listed", held)
    async with doors(bench) as both:
        edge_of(both.server)._tools.__self__.app.get_tool_input_schema = None
        sdk = sdk_of(both.server)
        config = {"a": "x" * SMALL_BODY_BYTES}
        first = asyncio.create_task(both.call("check_source", **bench.definition("a", config)))
        await at_work.wait()
        second = asyncio.create_task(listed(both.server, "b"))
        await until(lambda: edge_of(both.server)._large == 2)
        await settled()
        assert sdk.begun == ["a"]
        gate.set()
        assert not (await first).error
        await second
        assert sdk.begun == ["a", "b"]


class NotReading:
    """Notes the answers that the server cannot get rid of."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self.stuck_since = 0.0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def noted(told: Message) -> None:
            self.stuck_since = time.monotonic()
            await send(told)
            self.stuck_since = 0.0

        await self._app(scope, receive, noted)

    def stuck(self) -> bool:
        return self.stuck_since > 0 and time.monotonic() - self.stuck_since > 0.5


async def test_a_client_that_reads_nothing_keeps_no_turn(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over a socket: it sends requests of an unknown method with a large id until neither side
    takes more. The server then waits inside ``send`` with the beginning of an answer."""
    await identities(aconn)
    real = socket.create_server

    def small_buffers(*given: Any) -> socket.socket:
        made = real(*given)
        made.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)  # each connection inherits it
        return made

    monkeypatch.setattr(socket, "create_server", small_buffers)
    async with patient(db_url) as server:
        noting = NotReading(server.app)
        body = json.dumps(
            {
                **message("x/unknown", {"arguments": {"fill": "x" * SMALL_BODY_BYTES}}),
                "id": "i" * 1700,
            }
        ).encode()
        head = [*protocol_headers("x/unknown"), *server.bearer()]
        head += [("Host", "test"), ("Content-Length", str(len(body)))]
        lines = "".join(f"{key}: {value}\r\n" for key, value in head)
        wire = f"POST /mcp HTTP/1.1\r\n{lines}\r\n".encode() + body
        async with listening(noting) as url:
            loop = asyncio.get_running_loop()
            with socket.socket() as client:
                client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                client.setblocking(False)
                await loop.sock_connect(client, ("127.0.0.1", int(url.rpartition(":")[2])))

                async def flood() -> None:
                    while True:
                        await loop.sock_sendall(client, wire)

                flooding = asyncio.create_task(flood())
                await until_true(noting.stuck, 60)
                assert edge_of(server)._large == 1
                for _ in range(2):
                    await listed(server)
                assert noting.stuck()
                assert edge_of(server)._large == 1  # its place it keeps, as each place
                flooding.cancel()
                await asyncio.wait([flooding])
            await until(lambda: edge_of(server)._large == 0)


@pytest.mark.parametrize("kind", ENDS)
async def test_each_end_gives_the_turn_and_the_place_back(
    db_url: str, kind: Callable[[str, int], tuple[bytes, Headers]], mode: str
) -> None:
    async with patient(db_url) as server:
        body, headers = kind(mode, SMALL_BODY_BYTES)
        assert len(body) > SMALL_BODY_BYTES
        for _ in range(LARGE_AT_ONCE + 1):
            response = await server.post(body, [*headers, *server.bearer()])
            assert response.status_code < 500, response.text
        await asyncio.gather(*(listed(server) for _ in range(LARGE_AT_ONCE)))
        assert edge_of(server)._large == 0


async def test_an_app_that_raises_gives_the_turn_and_the_place_back(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def breaks(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("synthetic")

    async with patient(db_url) as server:
        with monkeypatch.context() as patched:
            patched.setattr(edge_of(server), "_tools", breaks)
            for _ in range(LARGE_AT_ONCE + 1):
                assert (await ask(server, large())).status_code == 503
        await asyncio.gather(*(listed(server) for _ in range(LARGE_AT_ONCE)))


@pytest.mark.parametrize("where", ["at work", "while it waits"])
async def test_a_client_that_leaves_gives_the_turn_and_the_place_back(
    db_url: str, where: str, mode: str
) -> None:
    """Over a socket. The body of one that left while it waited is not parsed."""
    async with patient(db_url) as server, listening(server.app) as url:
        sdk = sdk_of(server)
        sdk.hold("a")
        headers = [*protocol_headers("tools/list", mode=mode), *server.bearer()]

        async def post(name: str) -> None:
            async with httpx.AsyncClient(base_url=url) as http:
                await http.post("/mcp", content=large(name, mode=mode), headers=headers)

        first = asyncio.create_task(post("a"))
        await until(lambda: sdk.begun == ["a"])
        leaves = first
        try:
            if where == "while it waits":
                leaves = asyncio.create_task(post("b"))
                await until(lambda: edge_of(server)._large == 2)
            leaves.cancel()
            await asyncio.wait([leaves])
        finally:
            sdk.gates["a"].set()  # the listener waits for it
        await listed(server, "c", mode)
        assert sdk.begun == ["a", "c"]
        await asyncio.wait([first])
        await until(lambda: edge_of(server)._large == 0)


async def test_who_leaves_while_he_waits_gives_his_place_back_at_once(
    db_url: str, mode: str
) -> None:
    """``docs/work/M13-37.md``, criterion 2: over sockets, while the one before is still at work."""
    async with patient(db_url) as server, listening(server.app) as url:
        sdk, edge = sdk_of(server), edge_of(server)
        sdk.hold("a")
        headers = [*protocol_headers("tools/list", mode=mode), *server.bearer()]

        async def post(name: str) -> None:
            async with httpx.AsyncClient(base_url=url) as http:
                await http.post("/mcp", content=large(name, mode=mode), headers=headers)

        first = asyncio.create_task(listed(server, "a", mode))
        await until(lambda: sdk.begun == ["a"])
        leave = [asyncio.create_task(post("leaves")) for _ in range(LARGE_AT_ONCE - 1)]
        await until(lambda: edge._large == LARGE_AT_ONCE)
        assert (await ask(server, large(mode=mode), mode)).status_code == 503
        for each in leave:
            each.cancel()
        await until(lambda: edge._large == 1)
        others = [asyncio.create_task(listed(server, "b", mode)) for _ in leave]
        await until(lambda: edge._large == LARGE_AT_ONCE)
        assert sdk.begun == ["a"]
        sdk.gates["a"].set()
        await asyncio.gather(first, *others)
        assert sdk.begun == ["a", "b", "b", "b"]
        await until(lambda: edge._large == 0)


@pytest.mark.parametrize("protocol", [{}, MCP_PORT], ids=["uvicorn", "the MCP port"])
@pytest.mark.parametrize("where", ["in the line", "in the turn"])
async def test_one_that_leaves_with_a_byte_behind_its_body_is_not_parsed(
    db_url: str, monkeypatch: pytest.MonkeyPatch, where: str, protocol: dict[str, Any], mode: str
) -> None:
    """The byte comes while the body waits. The server stops reading then, until it is asked again:
    in the line after a time, which gives the place back, and in the turn at once."""
    if where == "in the turn":
        monkeypatch.setattr(body_turns, "AGAIN", 1e6)
    stopped = large_support.stopped_reading(monkeypatch)
    async with patient(db_url) as server, listening(server.app, **protocol) as url:
        sdk, edge = sdk_of(server), edge_of(server)
        sdk.hold("a")
        first = asyncio.create_task(listed(server, "a", mode))
        await until(lambda: sdk.begun == ["a"])
        headers = [*protocol_headers("tools/list", mode=mode), *server.bearer()]
        body = large("leaves", mode=mode)
        clients = [
            await large_support.connected(url, body, headers) for _ in range(LARGE_AT_ONCE - 1)
        ]
        await until(lambda: edge._large == LARGE_AT_ONCE)
        await large_support.leave_with_a_byte(clients, stopped)
        if where == "in the line":
            await until(lambda: edge._large == 1)
        sdk.gates["a"].set()
        await first
        await until(lambda: edge._large == 0)
        await listed(server, "b", mode)
        assert sdk.begun == ["a", "b"]


@pytest.mark.parametrize("late", range(LOOK_ROUNDS + 3))
async def test_a_look_at_the_client_loses_nothing(db_url: str, late: int) -> None:
    """Through the middleware of the app, where a message needs rounds of the event loop."""
    async with patient(db_url) as server:
        headers = [*LISTED, *server.bearer()]
        given = await large_support.nothing_is_lost(
            server.app, edge_of(server), headers, SMALL_BODY_BYTES, late
        )
        assert given or late < LOOK_ROUNDS
        assert not given or late > 0  # one that has left is seen: 5 rounds without a delay


# --- criterion 4: the bounds ----------------------------------------------------------------------


@pytest.mark.parametrize("length", [True, False], ids=["with a length", "without"])
@pytest.mark.parametrize("parts", [1, 3])
async def test_over_8_kib_a_body_takes_a_turn(db_url: str, length: bool, parts: int) -> None:
    """The bytes are counted: a length in the header says nothing here, and may be false."""
    async with patient(db_url) as server:
        taken: list[int] = []
        turns = edge_of(server)._turns
        real = turns.short_turn

        def noted() -> Any:
            taken.append(1)
            return real()

        turns.short_turn = noted
        for size, wanted in ((8 * 1024, 0), (8 * 1024 + 1, 1)):
            for told in ("2", str(size)) if length else ("",):
                taken.clear()
                body = large(size=size)
                step = -(-size // parts)
                sent: list[Message] = [
                    {
                        "type": "http.request",
                        "body": body[at : at + step],
                        "more_body": at + step < size,
                    }
                    for at in range(0, size, step)
                ]
                assert len(sent) == parts
                headers = [*LISTED, *server.bearer(), *([("Content-Length", told)] if told else [])]
                assert (await asked(server.app, "POST", headers, sent))[0] == 200
                assert len(taken) == wanted


@asynccontextmanager
async def four_are_held(server: Server) -> AsyncIterator[large_support.Sdk]:
    """All the places of large bodies: one is in its turn, three wait."""
    sdk = sdk_of(server)
    sdk.hold("held")
    tasks = [asyncio.create_task(listed(server, "held")) for _ in range(LARGE_AT_ONCE)]
    await until(lambda: (edge_of(server)._large, sdk.begun) == (LARGE_AT_ONCE, ["held"]))
    yield sdk
    sdk.gates["held"].set()
    await asyncio.gather(*tasks)


async def test_a_fifth_large_one_is_refused_and_the_stop_goes_through(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.bench.add("wiki")
        await bench.conn.execute("UPDATE sources SET enabled = true")
        async with four_are_held(both.server) as sdk:
            before = sdk.asked
            response = await ask(both.server, large())
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
            assert sdk.asked == before
            assert (await both.one("disable_source", source))["source"]["state"] == "draft"
            assert await bench.rows("SELECT enabled FROM sources") == [(False,)]
        await listed(both.server)


async def test_one_that_waits_too_long_is_refused_and_nothing_is_asked(db_url: str) -> None:
    """2 seconds: over the longest pause, for the last one here."""
    async with serving(db_url, operator_timeout_seconds=2) as server:
        sdk = sdk_of(server)
        sdk.hold("a")
        first = asyncio.create_task(listed(server, "a"))
        await until(lambda: sdk.begun == ["a"])
        arguments = {"name": "x", "connector_type": "web", "settings": {"a": "x" * 9000}}
        response = await server.raw_call("add_source", arguments)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert (sdk.begun, server.asked, server.connections.borrows) == (["a"], [], 0)
        sdk.gates["a"].set()
        await first
        await listed(server)


@pytest.mark.parametrize("where", AROUND)
@pytest.mark.parametrize("fill", [0, SMALL_BODY_BYTES], ids=["small", "large"])
async def test_what_is_not_the_arguments_is_at_most_2_kib(
    db_url: str, where: Callable[[dict[str, Any], str], bytes], fill: int, mode: str
) -> None:
    async with patient(db_url) as server:
        sdk = sdk_of(server)
        assert (await ask(server, of_envelope(where, 2 * 1024, fill, mode), mode)).is_success
        assert sdk.asked == 1
        response = await ask(server, of_envelope(where, 2 * 1024 + 1, fill, mode), mode)
        assert (response.status_code, response.content) == (413, TOO_LARGE)
        assert sdk.asked == 1
        await listed(server)


async def test_128_kib_of_settings_may_be_written_as_escapes(bench: Bench, mode: str) -> None:
    """The route refuses them for the 64 KiB that it stores, and takes the smaller ones."""
    async with doors(bench) as both:
        for size, wanted in ((MAX_WALKED_BYTES, "too_large"), (60 * 1024, "")):
            made = bench.definition("wiki", of_size(size, "\u7ef4"))
            params = {"name": "check_source", "arguments": made}
            assert len(json.dumps(message("tools/call", params, mode))) > 1.9 * size
            told = await both.call("check_source", mode=mode, **made)
            assert (code(told) if told.error else "") == wanted


@pytest.mark.parametrize("size", [1, MAX_ENVELOPE_BYTES, SMALL_BODY_BYTES])
async def test_what_is_no_message_gets_the_answer_of_the_sdk(
    db_url: str, size: int, mode: str
) -> None:
    async with patient(db_url) as server:
        for body, wanted in (
            (json.dumps(["x" * size]), -32600),
            (json.dumps("x" * size), -32600),
            ("{" + "x" * size, -32700),
        ):
            response = await ask(server, body.encode(), mode)
            assert (response.status_code, response.json()["error"]["code"]) == (400, wanted)


async def test_the_sdk_validates_a_call_once_and_asks_for_no_list(
    db_url: str, aconn: AConn, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each validation walks what is around the arguments."""
    await identities(aconn)
    seen: list[str] = []
    methods: Any = vars(runner)["_methods"]
    real, handler = methods.validate_client_request, mcp_server._Tools.listed

    def validated(method: str, *more: Any, **keys: Any) -> None:
        seen.append(method)
        real(method, *more, **keys)

    async def asks(*given: Any) -> Any:
        seen.append("the handler of the list")
        return await handler(*given)

    monkeypatch.setattr(methods, "validate_client_request", validated)
    monkeypatch.setattr(mcp_server._Tools, "listed", asks)
    async with patient(db_url) as server:
        assert not (await server.call("list_sources", {"limit": 5}, mode=mode)).error
        assert seen == ["tools/call"]


async def test_the_name_of_an_unknown_tool_is_in_no_record(
    db_url: str, mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    """With arguments, since the SDK asks for the schema of the tool only then."""
    caplog.set_level(logging.DEBUG)
    async with patient(db_url) as server:
        for name in (f"{CANARY}tool", "__class__"):
            told = await server.call(name, {"a": CANARY}, mode=mode)
            assert (told.text, told.error) == ("unknown_tool", True)
    logged = said(caplog)
    assert "tool call" in logged
    assert CANARY not in logged
    assert "Traceback" not in logged


def test_the_places_left_are_those_of_the_stop() -> None:
    assert mcp_edge.AT_ONCE - LARGE_AT_ONCE == 12
    assert (SMALL_BODY_BYTES, MAX_ENVELOPE_BYTES) == (8 * 1024, 2 * 1024)
