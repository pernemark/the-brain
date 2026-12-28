"""The service for Office files on a real listener, for its tests (M07-16).

All content is synthetic. The child is the real one unless a stub script changes it; what ends a
child's leftovers is a fake here, since the real one needs a container (``test_office_container``).
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import uvicorn

import brain.core.h11_patterns  # noqa: F401
from brain.core.http_reads import LISTENER
from brain.extraction.office_service import OfficeService


class Sweep:
    """Counts its calls; ``left`` makes it say that something stayed."""

    def __init__(self) -> None:
        self.calls = 0
        self.ended = 0
        self.left = False

    def __call__(self) -> bool:
        self.calls += 1
        return not self.left

    def end(self) -> None:
        self.ended += 1


@contextlib.asynccontextmanager
async def served(app: Any) -> AsyncIterator[str]:
    """``app`` on a loopback port with the listener's bounds; gives the base URL."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(app, lifespan="off", log_config=None, access_log=False, **LISTENER)
    )
    running = asyncio.ensure_future(server.serve(sockets=[listener]))
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        server.force_exit = True
        await running
        listener.close()


@contextlib.asynccontextmanager
async def service(sweep: Sweep | None = None, **options: Any) -> AsyncIterator[str]:
    sweep = Sweep() if sweep is None else sweep
    async with served(OfficeService(sweep, end=sweep.end, **options)) as base:
        yield base


Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@contextlib.asynccontextmanager
async def raw_server(handler: Handler) -> AsyncIterator[str]:
    """A server that says what ``handler`` writes: for answers no service of ours gives."""
    writers: list[asyncio.StreamWriter] = []

    async def handled(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        try:
            await handler(reader, writer)
        finally:
            writer.close()

    server = await asyncio.start_server(handled, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()
        for writer in writers:
            writer.close()
        await server.wait_closed()


async def request_head(reader: asyncio.StreamReader) -> bytes:
    """One request, its body read and dropped; the request line."""
    head = await reader.readuntil(b"\r\n\r\n")
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            await reader.readexactly(int(line.split(b":")[1]))
    return head.split(b"\r\n")[0]


def answers(status: str, body: bytes = b"", *, extra: str = "", length: int | None = None) -> bytes:
    size = len(body) if length is None else length
    head = f"HTTP/1.1 {status}\r\nContent-Length: {size}\r\nConnection: close\r\n{extra}\r\n"
    return head.encode() + body


def says(reply: bytes, seen: list[bytes] | None = None) -> Handler:
    """Healthy, and ``reply`` to whatever is posted."""

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = await request_head(reader)
        if seen is not None:
            seen.append(line)
        writer.write(answers("200 OK") if line.startswith(b"GET /healthz") else reply)
        await writer.drain()

    return handler


def closed_port() -> str:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{taken.getsockname()[1]}"
