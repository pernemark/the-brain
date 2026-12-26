"""Large bodies to the edge of an MCP server (``docs/work/M13-34.md``), of the readers' and of the
operators': requests of a size, and what stands between an edge and the SDK. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send
from uvicorn.protocols.http.flow_control import FlowControl

from brain.core import asgi_edge
from tests.mcp.support import (
    LEGACY,
    META,
    MODERN,
    Headers,
    message,
    protocol_headers,
    until,
)


def compact(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


def large(size: int, name: str = "", mode: str = MODERN) -> bytes:
    """A request for the list of the tools, of ``size`` bytes. The SDK does not look at the
    arguments of one."""
    made = message("tools/list", {"arguments": {"name": name, "fill": ""}}, mode)
    made["params"]["arguments"]["fill"] = "x" * (size - len(json.dumps(made)))
    body = json.dumps(made).encode()
    assert len(body) == size
    return body


class Sdk:
    """In front of the SDK's app of ``edge``: notes the bodies of more than ``small`` bytes that it
    is given, by the name in their arguments, and holds those that have a gate."""

    def __init__(self, edge: Any, small: int) -> None:
        self._real = edge._tools
        edge._tools = self
        self._small = small
        self.begun: list[str] = []
        self.asked = 0
        self.gates: dict[str, asyncio.Event] = {}

    def hold(self, *names: str) -> None:
        self.gates.update({name: asyncio.Event() for name in names})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.asked += 1
        body = await asgi_edge.read_body(receive, 1 << 20)
        if len(body) > self._small:
            name = json.loads(body)["params"]["arguments"].get("name", "")
            self.begun.append(name)
            if name in self.gates:
                await self.gates[name].wait()
        await self._real(scope, asgi_edge.read_already(body, receive), send)


# --- requests that end in other ways than a call: body and headers, of over ``size`` bytes --------


def _request(method: str, mode: str, size: int, **params: Any) -> tuple[bytes, Headers]:
    params["arguments"] = {"fill": "x" * size}
    return json.dumps(message(method, params, mode)).encode(), protocol_headers(method, mode=mode)


def initialize(mode: str, size: int) -> tuple[bytes, Headers]:
    about = {"protocolVersion": LEGACY, "clientInfo": {"name": "test", "version": "0"}}
    return _request("initialize", mode, size, capabilities={}, **about)


def unknown(mode: str, size: int) -> tuple[bytes, Headers]:
    return _request("x/unknown", mode, size)


def broken(mode: str, size: int) -> tuple[bytes, Headers]:
    body, headers = _request("tools/list", mode, size)
    return body[:-1], headers


def batch(mode: str, size: int) -> tuple[bytes, Headers]:
    body, headers = _request("tools/list", mode, size)
    return b"[" + body + b"]", headers


def notification(mode: str, size: int) -> tuple[bytes, Headers]:
    body, headers = _request("notifications/x", mode, size)
    made = json.loads(body)
    del made["id"]
    return json.dumps(made).encode(), headers


def null_id(mode: str, size: int) -> tuple[bytes, Headers]:
    body, headers = _request("notifications/x", mode, size)
    return json.dumps({**json.loads(body), "id": None}).encode(), headers


def wrong_type(mode: str, size: int) -> tuple[bytes, Headers]:
    body, headers = _request("tools/list", mode, size)
    plain = [pair for pair in headers if pair[0] != "Content-Type"]
    return body, [*plain, ("Content-Type", "text/plain")]


def large_envelope(mode: str, size: int) -> tuple[bytes, Headers]:
    return _request("tools/list", mode, size, fill="x" * size)


ENDS = [initialize, unknown, broken, batch, notification, null_id, wrong_type, large_envelope]


# --- what is around the arguments, with ``text`` in it --------------------------------------------


def in_meta(made: dict[str, Any], text: str) -> bytes:
    made["params"].setdefault("_meta", {})[f"{META}clientInfo"] = {"name": text, "version": "0"}
    return compact(made)


def in_the_id(made: dict[str, Any], text: str) -> bytes:
    return compact({**made, "id": text})


def in_an_unknown_key(made: dict[str, Any], text: str) -> bytes:
    return compact({**made, "zz": text})


def in_a_second_params(made: dict[str, Any], text: str) -> bytes:
    """Two equal keys: the parser takes the last one."""
    second = {**made["params"], "zz": text, "arguments": {}}
    return compact(made)[:-1] + b',"params":' + compact(second) + b"}"


AROUND = [in_meta, in_the_id, in_an_unknown_key, in_a_second_params]


def of_envelope(where: Any, size: int, fill: int, mode: str) -> bytes:
    """A request for the list whose part around the arguments has ``size`` bytes, and with ``fill``
    bytes in the arguments."""

    def made(text: str) -> bytes:
        body: bytes = where(message("tools/list", {"arguments": {"f": "x" * fill}}, mode), text)
        return body

    rest = json.loads(made(""))
    del rest["params"]["arguments"]
    return made("x" * (size - len(compact(rest))))


# --- a client that sends a byte behind its body, and leaves ---------------------------------------


def stopped_reading(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Has an entry for each time that uvicorn stopped reading a connection."""
    stopped: list[int] = []
    real = FlowControl.pause_reading

    def noted(flow: FlowControl) -> None:
        if not flow.read_paused:
            stopped.append(1)
        real(flow)

    monkeypatch.setattr(FlowControl, "pause_reading", noted)
    return stopped


async def connected(url: str, body: bytes, headers: Headers) -> asyncio.StreamWriter:
    """A connection on which a request to ``/mcp`` with ``body`` was sent."""
    _, writer = await asyncio.open_connection("127.0.0.1", int(url.rpartition(":")[2]))
    sent = [("Host", "test"), ("Content-Length", str(len(body))), *headers]
    lines = "".join(f"{key}: {value}\r\n" for key, value in sent)
    writer.write(f"POST /mcp HTTP/1.1\r\n{lines}\r\n".encode() + body)
    return writer


async def leave_with_a_byte(clients: list[asyncio.StreamWriter], stopped: list[int]) -> None:
    """Each sends one more byte, and when the server has stopped reading, leaves."""
    before = len(stopped)
    for client in clients:
        client.write(b"P")
    await until(lambda: len(stopped) == before + len(clients))
    for client in clients:
        client.close()
        await client.wait_closed()


# --- a client whose messages are slow to come through ---------------------------------------------


async def nothing_is_lost(app: Any, edge: Any, headers: Headers, small: int, late: int) -> bool:
    """A large request in three parts and then the word that its client has left. Each is taken from
    the server at once and is ``late`` rounds of the event loop on its way. Either the app behind
    ``edge`` is not asked, or it gets the whole body and then that word. Gives whether it was
    asked."""
    body = large(3 * small)
    left: list[Message] = [
        {"type": "http.request", "body": body[:small], "more_body": True},
        {"type": "http.request", "body": body[small : 2 * small], "more_body": True},
        {"type": "http.request", "body": body[2 * small :], "more_body": False},
        {"type": "http.disconnect"},
    ]
    got: list[object] = []

    async def receive() -> Message:
        if not left:
            await asyncio.Event().wait()
        told = left.pop(0)
        for _ in range(late):
            await asyncio.sleep(0)
        return told

    async def send(_: Message) -> None: ...

    async def behind(scope: Scope, receive: Receive, send: Send) -> None:
        got.append(await asgi_edge.read_body(receive, 1 << 20))
        got.append(await receive())
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    edge._tools = behind
    scope = {
        **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST"},
        **{"scheme": "http", "path": "/mcp", "raw_path": b"/mcp", "query_string": b""},
        **{"root_path": "", "client": ("198.51.100.7", 1), "server": ("test", 80)},
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers],
    }
    async with asyncio.timeout(20):
        await app(scope, receive, send)
    assert got in ([], [body, {"type": "http.disconnect"}])
    return bool(got)
