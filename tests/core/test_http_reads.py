"""What one connection may cost before the app has looked at it (``docs/work/M13-36.md``, second
amendment of 2026-12-26): a real uvicorn on loopback, and an app that says when it wants more.
Counted are bytes and calls, never seconds. Synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

from brain.core import http_reads
from brain.core.http_reads import ReadsOnDemand

READ, HEAD, LINES, UNASKED = 2048, 16 * 1024, 100, 8192
"""The decision's numbers, not the module's: whoever changes one there changes it here."""
LIMIT = 20.0
START = b"POST /x HTTP/1.1\r\nHost: h\r\n"
CHUNKED = START + b"Transfer-Encoding: chunked\r\n\r\n"
TINY = b"1\r\nx\r\n"


class Port:
    """The reads of the server's connections, and how many requests reached the app."""

    def __init__(self) -> None:
        self.number = 0
        self.reads: list[int] = []
        self.asked = 0
        self.bodies: list[bytes] = []

    @property
    def taken(self) -> int:
        return sum(self.reads)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(LIMIT):
        while not condition():
            await asyncio.sleep(0.005)


async def quiet(port: Port) -> int:
    """What the port has read once it reads no more: it stands still for many rounds of the loop."""
    still, last = 0, -1
    while still < 50:
        await asyncio.sleep(0.002)
        still, last = (still + 1 if port.taken == last else 0), port.taken
    return last


async def answer(send: Send, status: int, body: bytes = b"") -> None:
    length = [(b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": length})
    await send({"type": "http.response.body", "body": body})


@asynccontextmanager
async def serving(port: Port, app: ASGIApp) -> AsyncIterator[None]:
    class Noted(ReadsOnDemand):
        def data_received(self, data: bytes) -> None:
            port.reads.append(len(data))
            super().data_received(data)

    async def counted(scope: Scope, receive: Receive, send: Send) -> None:
        port.asked += 1
        await app(scope, receive, send)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        port.number = listener.getsockname()[1]
        config = uvicorn.Config(
            counted,
            http=Noted,
            ws="none",
            lifespan="off",
            log_config=None,
            h11_max_incomplete_event_size=http_reads.HEAD_BYTES,
            timeout_graceful_shutdown=1,  # for a test that fails
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await until(lambda: server.started)
            yield
        finally:
            server.should_exit = True
            await task


@asynccontextmanager
async def client(port: Port) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port.number)
    try:
        yield reader, writer
    finally:
        writer.transport.abort()


async def status(reader: asyncio.StreamReader) -> int:
    async with asyncio.timeout(LIMIT):
        return int((await reader.readline()).split()[1])


def echo(port: Port) -> ASGIApp:
    """An app that takes the whole body."""

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        more = True
        while more:
            event = await receive()
            port.bodies.append(event.get("body", b""))
            more = event.get("more_body", False)
        await answer(send, 200)

    return app


def run(test: Callable[[], Awaitable[Any]]) -> None:
    async def whole() -> None:
        await test()

    asyncio.run(whole())


def test_the_numbers_are_those_of_the_decision() -> None:
    assert http_reads.READ_BYTES == READ
    assert http_reads.HEAD_BYTES == HEAD
    assert http_reads.HEAD_LINES == LINES
    assert http_reads.UNASKED_BYTES == UNASKED
    assert http_reads.BACKLOG == 64


@pytest.mark.parametrize(
    ("body", "unasked"),
    [(TINY * 40_000, READ), (b"fffff\r\n" + b"x" * 0xFFFFF, UNASKED)],
    ids=["tiny", "one"],
)
def test_an_app_that_does_not_ask_gets_little_read(body: bytes, unasked: int) -> None:
    """And one that asks gets one read each time, however much the client has sent. Of many small
    chunks one read is enough (``docs/work/M12-98.md`` decision 2)."""
    port, again = Port(), asyncio.Event()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        most = len(CHUNKED) + unasked + READ
        assert unasked <= await quiet(port) <= most
        for _ in range(5):
            assert (await receive())["body"]
            most += READ
            assert await quiet(port) <= most
        again.set()
        await answer(send, 401)

    async def test() -> None:
        async with serving(port, app), client(port) as (_, writer):
            writer.write(CHUNKED + body)
            async with asyncio.timeout(LIMIT):
                await again.wait()
            assert max(port.reads) <= READ

    run(test)


def test_a_small_body_is_read_unasked() -> None:
    """It comes after the head, and nobody asks for it: unread, it would make a reset of the
    refusal."""
    port = Port()
    head = START + b"Content-Length: 7000\r\n\r\n"

    async def refuses(scope: Scope, receive: Receive, send: Send) -> None:
        await until(lambda: port.taken == len(head) + 7000)
        await answer(send, 401)

    async def test() -> None:
        async with serving(port, refuses), client(port) as (reader, writer):
            writer.write(head)
            await until(lambda: port.asked == 1)
            writer.write(b"x" * 7000)
            assert await status(reader) == 401

    run(test)


def test_half_the_head_of_a_chunk_does_not_end_the_reading() -> None:
    """The app waits for more, and the read brings nothing for it."""
    port = Port()

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            writer.write(CHUNKED + b"2710\r\n" + b"x" * 10_000 + b"\r\n")
            await until(lambda: len(b"".join(port.bodies)) == 10_000)
            for piece in (b"0", b"0", b"5\r\n", b"yyyyy\r\n", b"0\r", b"\n\r\n"):
                before = port.taken
                writer.write(piece)
                await until(lambda: port.taken == before + len(piece))  # noqa: B023
            assert await status(reader) == 200
            assert b"".join(port.bodies) == b"x" * 10_000 + b"yyyyy"

    run(test)


@pytest.mark.parametrize("size", [0, 1, 3000, UNASKED, 327_680])
@pytest.mark.parametrize("piece", [None, 4096, 7])
def test_an_app_that_asks_gets_the_whole_body(size: int, piece: int | None) -> None:
    port = Port()
    body = (b"0123456789abcdef" * 20_480)[:size]
    if piece is None:
        sent = START + f"Content-Length: {size}\r\n\r\n".encode() + body
    else:
        parts = [body[at : at + piece] for at in range(0, size, piece)]
        chunks = b"".join(f"{len(part):x}\r\n".encode() + part + b"\r\n" for part in parts)
        sent = CHUNKED + chunks + b"0\r\n\r\n"

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            writer.write(sent)
            assert await status(reader) == 200
            assert b"".join(port.bodies) == body
            assert max(port.reads) <= READ

    run(test)


def head(lines: int, size: int) -> bytes:
    """A head with ``lines`` lines for the app, each of ``size`` bytes but the first two."""
    return START + (b"a: ".ljust(size - 2, b"b") + b"\r\n") * (lines - 2) + b"\r\n"


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        (head(300, 20), 400),
        (head(50, 410), 400),
        (head(4000, 5), 400),
        (b"\x01no HTTP" + b"\r\n" * 150, 400),
        (head(90, 136), 200),
    ],
    ids=["300 lines", "20 KiB", "tiny lines", "no HTTP", "ordinary"],
)
def test_a_head_has_its_limits(sent: bytes, expected: int) -> None:
    """One answer: what the parser has refused is not refused again for its lines."""
    port = Port()
    errors: list[Any] = []

    async def test() -> None:
        asyncio.get_running_loop().set_exception_handler(lambda _, error: errors.append(error))
        async with serving(port, echo(port)), client(port) as (reader, writer):
            with contextlib.suppress(ConnectionError):
                writer.write(sent)
            assert await status(reader) == expected
            assert port.asked == (expected == 200)
            assert port.taken <= HEAD + READ
        assert errors == []

    run(test)


@pytest.mark.parametrize("more", [0, 1])
def test_the_last_line_that_is_allowed(more: int) -> None:
    """Each line in a read of its own: 100 are served, and one more is not."""
    port = Port()
    lines = head(LINES + more, 20)[:-2].splitlines(keepends=True)

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            for line in lines:
                before = port.taken
                writer.write(line)
                await until(lambda: port.taken == before + len(line))  # noqa: B023
            if not more:
                writer.write(b"\r\n")
            assert await status(reader) == (400 if more else 200)
            assert port.asked == (not more)

    run(test)
