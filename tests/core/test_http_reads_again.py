"""Several requests on one connection, and what comes behind a request (``docs/work/M12-98.md``
criteria 2 and 6): the class of ``brain.core.http_reads`` in a real uvicorn on loopback, with the
options that every listener has. Counted are bytes, requests and connections, never seconds: a test
goes on when the server has read what was sent. Synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

from brain.core import http_reads
from brain.core.http_reads import LISTENER, ReadsOnDemand
from tests.core.test_http_reads import (
    CHUNKED,
    HEAD,
    LIMIT,
    LINES,
    READ,
    START,
    TINY,
    UNASKED,
    Port,
    answer,
    client,
    echo,
    head,
    quiet,
    run,
    until,
)

GET = b"GET /y HTTP/1.1\r\nHost: h\r\n\r\n"
CLOSES = b"connection: close"
END = b"0\r\n\r\n"


class Again(Port):
    """What :class:`Port` notes, and what went wrong; the server with its connections."""

    def __init__(self) -> None:
        super().__init__()
        self.errors: list[Any] = []
        self.refused = 0  # how often uvicorn wrote that h11 refused what came
        self.server: uvicorn.Server | None = None

    @property
    def open(self) -> int:
        assert self.server is not None
        return len(self.server.server_state.connections)


class Errors(logging.Handler):
    """What uvicorn says of an app that raised, or of an answer that it could not send."""

    def __init__(self, port: Again) -> None:
        super().__init__(logging.WARNING)
        self._port = port

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.ERROR:
            self._port.errors.append((record.getMessage(), record.exc_info))
        elif record.getMessage().startswith("Invalid HTTP request"):
            self._port.refused += 1


@asynccontextmanager
async def serving(port: Again, app: ASGIApp) -> AsyncIterator[None]:
    """At the end nothing was raised, and the server has let go of every connection."""

    class Noted(ReadsOnDemand):
        def data_received(self, data: bytes) -> None:
            port.reads.append(len(data))
            super().data_received(data)

    async def counted(scope: Scope, receive: Receive, send: Send) -> None:
        port.asked += 1
        await app(scope, receive, send)

    noted = Errors(port)
    logging.getLogger("uvicorn.error").addHandler(noted)
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, error: port.errors.append(error))
    try:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port.number = listener.getsockname()[1]
            options: dict[str, Any] = {
                **LISTENER,
                "http": Noted,
                "lifespan": "off",
                "log_config": None,
            }
            config = uvicorn.Config(counted, **options, timeout_graceful_shutdown=1)
            port.server = server = uvicorn.Server(config)
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                await until(lambda: server.started)
                yield
                await until(lambda: port.open == 0)
                assert max(port.reads, default=0) <= READ
                assert port.errors == []
            finally:
                # All is checked. uvicorn's own stop would only sleep some tenths of a second.
                for each in server.servers:
                    each.close()
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    finally:
        logging.getLogger("uvicorn.error").removeHandler(noted)


async def one(reader: asyncio.StreamReader) -> tuple[int, bytes, bytes]:
    """The next answer: its status, its head in lower case and its body."""
    async with asyncio.timeout(LIMIT):
        said = (await reader.readuntil(b"\r\n\r\n")).lower()
        size = next(line for line in said.splitlines() if line.startswith(b"content-length"))
        return int(said[9:12]), said, await reader.readexactly(int(size.split(b":")[1]))


async def rest(reader: asyncio.StreamReader) -> bytes:
    """What comes until the server closes the connection, whether or not it is reset."""
    said = b""
    async with asyncio.timeout(LIMIT):
        with contextlib.suppress(ConnectionError):
            while more := await reader.read(1 << 16):
                said += more
    return said


async def tell(port: Again, writer: asyncio.StreamWriter, data: bytes) -> None:
    """Send ``data``, and wait until the server has read it."""
    before = port.taken
    writer.write(data)
    await until(lambda: port.taken == before + len(data))


def sized(body: bytes) -> bytes:
    return START + b"Content-Length: %d\r\n\r\n" % len(body) + body


def pieces(body: bytes, size: int) -> bytes:
    parts = [body[at : at + size] for at in range(0, len(body), size)]
    return CHUNKED + b"".join(b"%x\r\n%b\r\n" % (len(part), part) for part in parts) + END


async def refuse(scope: Scope, receive: Receive, send: Send) -> None:
    """Without a look at the body."""
    await answer(send, 401, b"no")


class Halves:
    """An app that sends its answer in two pieces, each when the test lets it."""

    def __init__(self, *, reads: bool = False) -> None:
        self.head, self.end = asyncio.Event(), asyncio.Event()
        self._reads = reads

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path"] == "/y":
            await answer(send, 200, b"next")
            return
        while self._reads and (await receive()).get("more_body"):
            pass
        await self.head.wait()
        length = [(b"content-length", b"4")]
        await send({"type": "http.response.start", "status": 401, "headers": length})
        await send({"type": "http.response.body", "body": b"ha", "more_body": True})
        await self.end.wait()
        await send({"type": "http.response.body", "body": b"lf"})


# --- honest clients ------------------------------------------------------------------------------


def test_a_listener_has_these_options() -> None:
    assert dict(LISTENER) == {
        "http": ReadsOnDemand,
        "ws": "none",
        "h11_max_incomplete_event_size": 32 * 1024,
        "backlog": 64,
    }
    assert http_reads.LONG_HEAD_BYTES == 2 * HEAD


def test_the_number_of_requests_changes_nothing() -> None:
    """Bodies of every kind, and heads with as many lines as are allowed, on one connection."""
    port = Again()
    bodies = [b"", b"x" * 10, b"x" * 20_000, b"y" * 100_000, b"\n" * 5000, b"z\n" * 200] * 17

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            for body in bodies:
                port.bodies.clear()
                writer.write(sized(body))
                assert (await one(reader))[0] == 200
                assert b"".join(port.bodies) == body
                writer.write(head(LINES - 1, 20))
                assert (await one(reader))[0] == 200
        assert port.asked == 2 * len(bodies)

    run(test)


@pytest.mark.parametrize("size", [1, 100, 4096])
def test_a_small_body_in_chunks_that_comes_with_its_head_keeps_the_connection(size: int) -> None:
    port = Again()

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            for _ in range(20):
                port.bodies.clear()
                writer.write(pieces(b"x" * 20, size))
                status, said, _ = await one(reader)
                assert (status, CLOSES in said) == (200, False)
                assert b"".join(port.bodies) == b"x" * 20

    run(test)


def test_many_requests_that_come_at_once() -> None:
    port = Again()

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            writer.write(GET * 401)
            for _ in range(401):
                assert (await one(reader))[0] == 200

    run(test)


def test_a_refused_body_of_many_lines_and_the_requests_after_it() -> None:
    port = Again()

    async def test() -> None:
        async with serving(port, refuse), client(port) as (reader, writer):
            for _ in range(5):
                writer.write(sized(b"\n" * 100_000))
                assert (await one(reader))[0] == 401
            writer.write(head(99, 20))
            assert (await one(reader))[0] == 401
            writer.write(head(300, 20))
            assert (await rest(reader)).startswith(b"HTTP/1.1 400 ")
        assert port.asked == 6

    run(test)


@pytest.mark.parametrize("before", [0, 1, 5])
@pytest.mark.parametrize("more", [0, 1])
def test_a_later_head_is_counted_over_all_its_pieces(before: int, more: int) -> None:
    port = Again()

    async def test() -> None:
        async with serving(port, refuse), client(port) as (reader, writer):
            for _ in range(before):
                writer.write(sized(b"\n" * 3000))
                assert (await one(reader))[0] == 401
            await until(lambda: port.taken == before * len(sized(b"\n" * 3000)))
            for line in head(LINES + more, 20)[:-2].splitlines(keepends=True):
                await tell(port, writer, line)
            if not more:
                writer.write(b"\r\n")
            assert (await reader.readline()).split()[1] == (b"400" if more else b"401")

    run(test)


def test_expect_100_continue() -> None:
    port = Again()
    asks = START + b"Expect: 100-continue\r\nContent-Length: 9000\r\n\r\n"

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            for _ in range(3):
                writer.write(asks)
                async with asyncio.timeout(LIMIT):
                    assert b" 100 " in await reader.readuntil(b"\r\n\r\n")
                writer.write(b"x" * 9000)
                assert (await one(reader))[0] == 200
        assert b"".join(port.bodies) == b"x" * 27_000

    run(test)


BLANKS = b'{"a":' + b" " * 300 + b'1, "b": "x:' + b"\t" * 300 + b'"}'


@pytest.mark.parametrize("size", [1, 50, 4096])
@pytest.mark.parametrize("chunks", [False, True], ids=["length", "chunks"])
def test_blanks_after_a_colon_of_a_body_arrive(size: int, chunks: bool) -> None:
    """In the read of the head and in others; and the next request is served."""
    port = Again()
    sent = pieces(BLANKS, size) if chunks else sized(BLANKS)

    async def test() -> None:
        async with serving(port, echo(port)), client(port) as (reader, writer):
            writer.write(sent if chunks else sent * 2 + GET)
            for _ in range(1 if chunks else 3):
                assert (await one(reader))[0] == 200
            assert b"".join(port.bodies) == (BLANKS if chunks else BLANKS * 2)

    run(test)


# --- what is read unasked, for each request ------------------------------------------------------


def test_a_later_body_is_read_as_far_as_the_first_one() -> None:
    """While the app does not ask; the rest of it when the answer is out."""
    port, taken = Again(), []
    size = 60_000

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        begun = (port.asked - 1) * len(sized(b"x" * size))
        taken.append(await quiet(port) - begun)
        await answer(send, 401)

    async def test() -> None:
        async with serving(port, app), client(port) as (reader, writer):
            for turn in range(1, 5):
                writer.write(sized(b"x" * size))
                assert (await one(reader))[0] == 401
                await until(lambda: port.taken == turn * len(sized(b"x" * size)))  # noqa: B023
        assert len(set(taken)) == 1
        assert UNASKED <= taken[0] <= len(sized(b"")) + 8 + UNASKED + READ

    run(test)


# --- a body in chunks ----------------------------------------------------------------------------


@pytest.mark.parametrize("when", ["alone", "together", "while it is answered"])
def test_a_body_in_chunks_is_the_last_of_its_connection(when: str) -> None:
    """It says so, and nothing behind its answer is parsed, whenever the request was read."""
    port, halves = Again(), Halves()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await (halves if scope["path"] == "/z" else refuse)(scope, receive, send)

    async def test() -> None:
        async with serving(port, app), client(port) as (reader, writer):
            first = GET.replace(b"/y", b"/z")
            if when == "alone":
                halves.end.set()
            elif when == "together":
                await tell(port, writer, first + CHUNKED)
            else:
                await tell(port, writer, first)
                halves.head.set()
                async with asyncio.timeout(LIMIT):
                    await reader.readuntil(b"ha")
                await tell(port, writer, CHUNKED)
            halves.head.set()
            halves.end.set()
            if when == "alone":
                writer.write(CHUNKED)
            elif when == "together":
                assert (await one(reader))[0] == 401
            else:
                async with asyncio.timeout(LIMIT):
                    assert await reader.readexactly(2) == b"lf"
            status, said, _ = await one(reader)
            assert (status, CLOSES in said) == (401, True)
            taken = port.taken
            with contextlib.suppress(ConnectionError):
                writer.write(TINY * 40_000)
            assert await rest(reader) == b""
            await until(lambda: port.open == 0)
            assert port.taken == taken

    run(test)


@pytest.mark.parametrize(
    ("first", "then"),
    [(CHUNKED + TINY, TINY * 2000), (START + b"Content-Length: 20000\r\n\r\nx", b"\n" * 9000)],
    ids=["chunks", "length"],
)
@pytest.mark.parametrize("before", [b"", GET], ids=["alone", "behind another"])
def test_a_client_that_goes_on_after_the_answer_and_leaves_is_let_go(
    first: bytes, then: bytes, before: bytes
) -> None:
    port = Again()

    async def leaves() -> None:
        async with client(port) as (reader, writer):
            writer.write(before + first)
            for _ in range(2 if before else 1):
                assert (await one(reader))[0] == 401
            with contextlib.suppress(ConnectionError):
                writer.write(then)
                await writer.drain()

    async def test() -> None:
        async with serving(port, refuse):  # which waits at its end until none is open
            await asyncio.gather(*(leaves() for _ in range(30)))

    run(test)


# --- what comes while an answer is under way -----------------------------------------------------


def test_the_lines_of_a_body_are_no_head_while_its_answer_is_half_out() -> None:
    port, halves = Again(), Halves()

    async def test() -> None:
        async with serving(port, halves), client(port) as (reader, writer):
            sent = sized(b"\n" * 6000)
            await tell(port, writer, sent[:-6000])
            halves.head.set()
            async with asyncio.timeout(LIMIT):
                await reader.readuntil(b"ha")
            await tell(port, writer, sent[-6000:])
            halves.end.set()
            async with asyncio.timeout(LIMIT):
                assert await reader.readexactly(2) == b"lf"
            writer.write(GET)
            status, _, body = await one(reader)
            assert (status, body) == (200, b"next")

    run(test)


def test_the_rest_of_a_refused_body_is_no_head_either() -> None:
    port = Again()
    late = b"a:" + b" " * 300 + b"\0" + b"\r\n" * 3000

    async def test() -> None:
        async with serving(port, refuse), client(port) as (reader, writer):
            writer.write(START + b"Content-Length: %d\r\n\r\n" % len(late))
            assert (await one(reader))[0] == 401
            writer.write(late + GET)
            assert (await one(reader))[0] == 401
        assert port.asked == 2

    run(test)


def test_a_whole_request_that_waits_may_have_many_lines_in_its_body() -> None:
    port, halves = Again(), Halves()

    async def test() -> None:
        async with serving(port, halves), client(port) as (reader, writer):
            await tell(port, writer, sized(b"") + sized(b"\n" * 1500))
            halves.head.set()
            halves.end.set()
            writer.write(GET)
            assert [(await one(reader))[0] for _ in range(3)] == [401, 401, 200]

    run(test)


FAULTS = {
    "trailers of 200 lines": END[:-2] + b"a: b\r\n" * 200,
    "a chunk that is none": b"zz\r\n",
    "a trailer that is none": END[:-2] + b"\0\r\n\r\n",
}


@pytest.mark.parametrize("fault", FAULTS.values(), ids=FAULTS.keys())
@pytest.mark.parametrize("begun", [False, True], ids=["no answer yet", "half an answer"])
def test_a_body_that_is_refused(fault: bytes, begun: bool) -> None:
    """``400``, or the end of the connection when h11 allows no second answer."""
    port, halves = Again(), Halves()

    async def test() -> None:
        async with serving(port, halves), client(port) as (reader, writer):
            await tell(port, writer, CHUNKED + TINY)
            if begun:
                halves.head.set()
                async with asyncio.timeout(LIMIT):
                    assert (await reader.readuntil(b"ha")).startswith(b"HTTP/1.1 401 ")
            await tell(port, writer, fault)
            said = await rest(reader)
            assert said == b"" if begun else said.startswith(b"HTTP/1.1 400 ")
            await until(lambda: port.open == 0)
            halves.head.set()
            halves.end.set()

    run(test)


def test_trailers() -> None:
    port = Again()
    body = CHUNKED + TINY + END[:-2]

    async def test() -> None:
        async with serving(port, echo(port)):
            for lines, size, expected in ((99, 6, b"200"), (300, 20, b"400")):
                async with client(port) as (reader, writer):
                    await tell(port, writer, body)
                    line = b"a: ".ljust(size - 2, b"b") + b"\r\n"
                    writer.write(line * lines + b"\r\n")
                    assert (await rest(reader))[9:12] == expected

    run(test)


# The client says ``Connection: close`` itself, or its body in chunks ends the connection.
LAST = {
    "chunks": [CHUNKED, TINY + END],
    "its own word": [START + b"Connection: close\r\nContent-Length: 1\r\n\r\nx"],
    "HTTP/1.0": [b"POST /x HTTP/1.0\r\nContent-Length: 1\r\n\r\nx"],
}
BEHIND = {
    "a request": GET,
    "a blank line": b"\r\n",
    "no HTTP": b"\0\0\r\n\r\n",
    "many requests": GET * 400,
}


@pytest.mark.parametrize("last", LAST.values(), ids=LAST.keys())
@pytest.mark.parametrize("behind", BEHIND.values(), ids=BEHIND.keys())
@pytest.mark.parametrize("begun", [False, True], ids=["no answer yet", "half an answer"])
def test_nothing_behind_the_last_request_cuts_off_its_answer(
    last: list[bytes], behind: bytes, begun: bool
) -> None:
    """And nothing there is answered."""
    port, halves = Again(), Halves(reads=True)

    async def test() -> None:
        async with serving(port, halves), client(port) as (reader, writer):
            for part in last:
                await tell(port, writer, part)
            if begun:
                halves.head.set()
                async with asyncio.timeout(LIMIT):
                    assert (await reader.readuntil(b"ha")).startswith(b"HTTP/1.1 401 ")
            writer.write(behind)
            await until(lambda: port.taken > sum(map(len, last)))
            await quiet(port)
            halves.head.set()
            halves.end.set()
            said = await rest(reader)
            assert said == b"lf" if begun else said.endswith(b"\r\n\r\nhalf")
        assert port.asked == 1

    run(test)


@pytest.mark.parametrize("last", LAST.values(), ids=LAST.keys())
def test_little_is_read_behind_the_last_request_before_the_app_asks(last: list[bytes]) -> None:
    port, halves = Again(), Halves()

    async def test() -> None:
        async with serving(port, halves), client(port) as (_, writer):
            for part in last:
                await tell(port, writer, part)
            writer.write(GET * 10_000)
            await quiet(port)
            assert port.taken <= sum(map(len, last)) + UNASKED + READ
            halves.head.set()
            halves.end.set()

    run(test)


@pytest.mark.parametrize("last", LAST.values(), ids=LAST.keys())
def test_a_client_that_leaves_is_noticed_behind_all_that_it_sent(last: list[bytes]) -> None:
    """However much it is. h11 sees one read of it at most, so the log has at most one record."""
    port, told = Again(), []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while (event := await receive()).get("more_body"):
            pass
        assert event["type"] == "http.request"
        told.append("body")
        told.append((await receive())["type"])

    async def test() -> None:
        async with serving(port, app):
            async with client(port) as (_, writer):
                for part in last:
                    await tell(port, writer, part)
                await until(lambda: told == ["body"])
                await tell(port, writer, GET * 2000)
            await until(lambda: told == ["body", "http.disconnect"])
            assert len(port.reads) > 20
            assert port.refused <= 1

    run(test)
