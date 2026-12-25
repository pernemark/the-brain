"""How many requests the endpoint of the operator MCP server holds at once (``docs/work/M13-15.md``,
the second amendment of 2026-12-25, decision 4). By ASGI alone, against the real app and
PostgreSQL. Synthetic data."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.core.identity import Caller
from brain.operations import mcp_edge, mcp_limits
from brain.operations.mcp_edge import AT_ONCE, MAX_BODY_BYTES
from brain.operations.operator_access import MCP_NAME
from brain.testing.fake_identity import FakeAuthenticator
from tests.mcp.support import Headers, message, protocol_headers
from tests.operations.console_support import LIST
from tests.operations.console_write_support import Bench, until
from tests.operations.mcp_support import CLIENT, Server, identities, serving
from tests.operations.support import (
    FORBIDDEN_BODY,
    HOUR,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    operator,
)

pytestmark = pytest.mark.anyio

LISTED = json.dumps(message("tools/list")).encode()


def part(body: bytes, more: bool = False) -> Message:
    return {"type": "http.request", "body": body, "more_body": more}


LEAVES: Message = {"type": "http.disconnect"}


class Asking:
    """One request to ``/mcp`` whose client sends ``parts`` and then nothing."""

    def __init__(self, server: Server, headers: Headers, *parts: Message) -> None:
        self.reads = 0
        self.sent: list[Message] = []
        self._server = server
        self._headers = [*protocol_headers("tools/list"), *headers]
        self._parts = list(parts)

    async def _receive(self) -> Message:
        self.reads += 1
        if not self._parts:
            await asyncio.Event().wait()
        return self._parts.pop(0)

    async def _send(self, told: Message) -> None:
        self.sent.append(told)

    async def __call__(self) -> tuple[int, bytes]:
        raw = [(key.lower().encode(), value.encode()) for key, value in self._headers]
        scope = {
            **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1"},
            **{"method": "POST", "scheme": "http", "path": "/mcp", "raw_path": b"/mcp"},
            **{"query_string": b"", "root_path": "", "client": CLIENT, "server": ("test", 80)},
            "headers": raw,
        }
        await self._server.app(scope, self._receive, self._send)
        stored = [value for key, value in self.sent[0]["headers"] if key == b"cache-control"]
        assert stored == [b"no-store"]
        return self.sent[0]["status"], b"".join(each.get("body", b"") for each in self.sent[1:])


class Holding:
    """All places taken, each by a request whose body does not end; given back at the end."""

    def __init__(self, server: Server) -> None:
        self._asking = [Asking(server, server.bearer(), part(b"{", True)) for _ in range(AT_ONCE)]
        self._tasks: list[asyncio.Task[tuple[int, bytes]]] = []

    async def __aenter__(self) -> None:
        self._tasks = [asyncio.create_task(each()) for each in self._asking]
        await until(lambda: all(each.reads == 2 for each in self._asking))

    async def __aexit__(self, *error: object) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


async def test_one_more_is_refused_at_once_and_nothing_of_it_is_read(db_url: str) -> None:
    async with serving(db_url, operator_timeout_seconds=30) as server:
        async with Holding(server):
            more = Asking(server, server.bearer(), part(LISTED))
            started = time.monotonic()
            assert await more() == (503, UNAVAILABLE_BODY)
            assert time.monotonic() - started < 5
            assert more.reads == 0
            # The checks before it answer as ever.
            origin = [*server.bearer(), ("Origin", "http://test")]
            assert await Asking(server, origin)() == (403, FORBIDDEN_BODY)
            assert await Asking(server, [])() == (401, UNAUTHORIZED_BODY)
        assert (server.asked, server.connections.borrows) == ([], 0)
        assert (await Asking(server, server.bearer(), part(LISTED))())[0] == 200


async def test_the_console_answers_and_switches_off_while_all_places_are_taken(
    bench: Bench,
) -> None:
    await identities(bench.conn)
    source = await bench.ready(on=True)
    path = f"{LIST}/{source['id']}"
    async with (
        serving(bench.url, connector_types=[bench.type], **bench.changes) as server,
        Holding(server),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(server.app), base_url="http://test"
        ) as http,
    ):
        assert (await Asking(server, server.bearer())())[0] == 503
        own = {"Authorization": f"Bearer {server.console.token()}"}
        for shown in ("/", LIST, path, "/metrics"):
            assert (await http.get(shown, headers=own)).status_code == 200, shown
        assert (await http.get(path, headers=own)).json()["source"]["state"] == "on"
        off = await http.post(f"{path}/disable", headers=own, json={})
        assert (off.status_code, off.json()["source"]["state"]) == (200, "draft")  # never synced


class Slow(FakeAuthenticator):
    """It holds every token that is not good until it is let go."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = 0
        self.gate = asyncio.Event()

    async def authenticate(self, credentials: str) -> Caller:
        if credentials.startswith("wrong"):
            self.waiting += 1
            await self.gate.wait()
        return await super().authenticate(credentials)


async def test_nobody_without_the_token_takes_a_place(db_url: str) -> None:
    fake = Slow()
    async with serving(db_url, mcp_authenticator=fake) as server:
        good = [("Authorization", f"Bearer {fake.issue('service', MCP_NAME, HOUR)}")]
        wrong = [("Authorization", "Bearer wrong")]
        asking = [Asking(server, wrong, part(b"{", True)) for _ in range(2 * AT_ONCE)]
        tasks = [asyncio.create_task(each()) for each in asking]
        await until(lambda: fake.waiting == len(tasks))
        assert (await Asking(server, good, part(LISTED))())[0] == 200
        fake.gate.set()
        assert await asyncio.gather(*tasks) == [(401, UNAUTHORIZED_BODY)] * len(tasks)
        for _ in range(2 * AT_ONCE):
            origin = [*good, ("Origin", "http://test")]
            assert (await Asking(server, origin, part(b"{", True))())[0] == 403
        assert (await Asking(server, good, part(LISTED))())[0] == 200


@pytest.mark.parametrize(
    ("parts", "status"),
    [
        ((part(LISTED),), 200),
        ((part(b"{"),), 400),
        ((part(b"x" * (MAX_BODY_BYTES + 1)),), 413),
        ((part(b"{", True),), 503),
        ((part(b"{", True), LEAVES), 503),
    ],
    ids=["an answer", "no message", "too large", "in no time", "a client that leaves"],
)
async def test_each_end_gives_the_place_back(
    db_url: str, parts: tuple[Message, ...], status: int
) -> None:
    async with serving(db_url, operator_timeout_seconds=1) as server:
        ended = [Asking(server, server.bearer(), *parts)() for _ in range(AT_ONCE)]
        assert [each for each, _ in await asyncio.gather(*ended)] == [status] * AT_ONCE
        assert (await Asking(server, server.bearer(), part(LISTED))())[0] == 200


class SlowReader(Asking):
    """Its whole body is there at once, and it takes nothing of the answer until it is let go."""

    def __init__(self, server: Server, gate: asyncio.Event) -> None:
        super().__init__(server, server.bearer(), part(LISTED))
        self.answered = False
        self._gate = gate

    async def _send(self, told: Message) -> None:
        self.answered = True
        await self._gate.wait()
        await super()._send(told)


async def test_a_place_is_held_until_the_answer_has_gone(db_url: str) -> None:
    """Not only until the body has come: the memory of the answer counts too."""
    async with serving(db_url, operator_timeout_seconds=30) as server:
        gate = asyncio.Event()
        slow = [SlowReader(server, gate) for _ in range(AT_ONCE)]
        tasks = [asyncio.create_task(each()) for each in slow]
        await until(lambda: all(each.answered for each in slow))
        more = Asking(server, server.bearer(), part(LISTED))
        assert await more() == (503, UNAVAILABLE_BODY)
        assert more.reads == 0
        gate.set()
        assert [status for status, _ in await asyncio.gather(*tasks)] == [200] * AT_ONCE
        assert (await Asking(server, server.bearer(), part(LISTED))())[0] == 200


async def test_a_cancelled_request_gives_the_place_back(db_url: str) -> None:
    async with serving(db_url, operator_timeout_seconds=30) as server:
        for _ in range(2):
            async with Holding(server):
                assert (await Asking(server, server.bearer())())[0] == 503
        assert (await Asking(server, server.bearer(), part(LISTED))())[0] == 200


async def test_an_exception_and_a_refused_call_give_the_place_back(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def breaks(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("synthetic")

    await identities(aconn)
    await operator(aconn, MCP_NAME, enabled=False)
    async with serving(db_url) as server:
        edge: Any = server.app.router.routes[-1].app
        assert type(edge) is mcp_edge.Edge
        real = edge._tools
        monkeypatch.setattr(edge, "_tools", breaks)
        for _ in range(AT_ONCE):
            assert (await Asking(server, server.bearer(), part(LISTED))())[0] == 503
        monkeypatch.setattr(edge, "_tools", real)
        for _ in range(AT_ONCE):
            assert (await server.raw_call("list_sources")).status_code == 403
        assert (await Asking(server, server.bearer(), part(LISTED))())[0] == 200


def test_the_places_are_more_than_the_calls_at_once() -> None:
    """So a client that calls too often is told ``rate_limited`` and gets no 503."""
    assert mcp_limits.AT_ONCE < AT_ONCE
