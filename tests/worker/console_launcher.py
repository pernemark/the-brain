"""A test-only entry for the console process (M13-7): ``brain.worker.console.main`` with one fake
connector type registered through its own ``connectors`` parameter, and with the faults a test asks
for. The network guard is installed first. Synthetic data only.

``python -m tests.worker.console_launcher <type> <said fd> <heard fd> <fault>...``. A fault says one
line on the first pipe when it is reached. One that can be released then reads one line of the
second pipe and goes on; every other one waits for ever, as on a dead mount.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import uvicorn
from fastapi import FastAPI

from brain.config import read_secret
from brain.core import operator_request_loop, operator_token
from brain.core.connector_api import Discovery, Source
from brain.core.db import Database
from brain.core.git_calls import GitCall
from brain.core.git_process import ProcessRunner
from brain.operations.app import create_operator_app
from brain.testing import netguard
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import console, console_listeners

STORE_THREAD = "operator-credential-directory"


class Pipes:
    def __init__(self, said: int, heard: int) -> None:
        self._said = said
        self._heard = os.fdopen(heard, "r", encoding="ascii")
        self._lock = threading.Lock()

    def say(self, line: str) -> None:
        os.write(self._said, f"{line}\n".encode("ascii"))

    def ask(self, line: str) -> None:
        """Say the line, then wait for the test's."""
        self.say(line)
        with self._lock:
            assert self._heard.readline()

    def hang(self, line: str) -> None:
        self.say(line)
        threading.Event().wait()


class Connector(FakeConnector):
    """``discover`` does what the source's settings ask for under ``do``."""

    pipes: Pipes

    async def discover(self, source: Source) -> Discovery:
        wanted = source.config.get("do")
        if wanted == "pool":  # a dead file share: a thread of the loop's default pool
            count = int(source.config.get("threads", 1))
            waits = [asyncio.to_thread(self.pipes.hang, "pool") for _ in range(count)]
            await asyncio.gather(*waits)
        elif wanted == "git":
            await _git(str(source.config["mark"]), self.pipes)
        elif wanted == "ignore":
            self.pipes.say("ignore")
            await _ignore()
        elif wanted == "once":  # the first test of all, in any process, waits until it is cancelled
            mark = Path(str(source.config["mark"]))
            if not mark.exists():
                mark.touch()
                self.pipes.say("once")
                await asyncio.Event().wait()
        return await super().discover(source)


async def _ignore() -> None:
    """Never ends, whoever cancels it."""
    while True:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(3600)


async def _git(mark: str, pipes: Pipes) -> None:
    """A real ``git`` child with a child of its own, through the mirror store's own runner."""
    call = GitCall(
        ("git", "-c", f"alias.hang=!echo {mark} >&2; sleep 3600.{mark}", "hang"),
        {"PATH": "/usr/bin:/bin"},
        Path("/"),
        3600.0,
        1 << 20,
    )
    running = asyncio.create_task(ProcessRunner(1).run(call))
    pipes.say("git")
    await running


def _patched_rename(before: Callable[[], None]) -> None:
    real = os.rename

    def rename(*args: Any, **kwargs: Any) -> None:
        if threading.current_thread().name == STORE_THREAD:
            before()
        real(*args, **kwargs)

    os.rename = rename


def _exit_gate(pipes: Pipes) -> None:
    real = os._exit

    def gated(status: int) -> NoReturn:
        pipes.ask(f"exit {status}")
        real(status)

    os._exit = gated


_token_reads = [0]


def _token_gate(pipes: Pipes) -> None:
    """The first read of a token is held with what it has read; the later ones are free. How many
    there were is at ``/tokens`` (``routes``)."""
    first = threading.Lock()

    def read(*args: Any) -> Any:
        _token_reads[0] += 1
        found = read_secret(*args)
        if first.acquire(blocking=False):
            pipes.ask("token")
        return found

    setattr(operator_token, "read_secret", read)  # noqa: B010


def _listdir(pipes: Pipes) -> None:
    real = os.listdir

    def listdir(path: Any = ".") -> Any:
        if isinstance(path, int):
            pipes.hang("listdir")
        return real(path)

    os.listdir = listdir


def _early(pipes: Pipes) -> None:
    """In the lifespan's start: the handlers are set and the port is not open."""
    real = Database.open

    async def opened(self: Database) -> None:
        pipes.ask("early")
        await real(self)

    Database.open = opened  # type: ignore[method-assign]


def _unclosed(pipes: Pipes) -> None:
    async def close(self: Database) -> None:
        pipes.say("close")
        await asyncio.Event().wait()

    Database.close = close  # type: ignore[method-assign]


def _broken_close(pipes: Pipes) -> None:
    async def close(self: Database) -> None:
        pipes.say("close")
        raise ConnectionError("canary-error-text")

    Database.close = close  # type: ignore[method-assign]


def _open_files() -> int:
    return len(os.listdir("/proc/self/fd"))


def _at_each_connection(note: Callable[[asyncio.Transport], None]) -> None:
    """``note`` for each connection that the MCP port accepts, before anything else sees it."""
    protocol = console_listeners._McpProtocol
    real = protocol.connection_made

    def made(self: Any, transport: asyncio.Transport) -> None:
        note(transport)
        real(self, transport)

    protocol.connection_made = made  # type: ignore[method-assign]


def _at_each_read(note: Callable[[Any, int], None]) -> None:
    """``note`` with the connection and the bytes, for each read of the MCP port."""
    protocol = console_listeners._McpProtocol
    real = protocol.data_received

    def received(self: Any, data: bytes) -> None:
        note(self, len(data))
        real(self, data)

    protocol.data_received = received  # type: ignore[method-assign]


def _narrow(pipes: Pipes) -> None:
    """The kernel and the event loop keep next to nothing of an answer that nobody reads."""

    def narrowed(transport: asyncio.Transport) -> None:
        transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1)
        transport.set_write_buffer_limits(0)

    _at_each_connection(narrowed)


def _heads(seconds: float) -> Callable[[Pipes], None]:
    """Another time for the head of a request at the MCP port. Its warning comes once."""

    def limited(pipes: Pipes) -> None:
        setattr(console_listeners, "HEAD_SECONDS", seconds)  # noqa: B010
        setattr(console_listeners, "WARN_SECONDS", 3600.0)  # noqa: B010

    return limited


def _no_request(pipes: Pipes) -> None:
    """Whoever carries requests out waits for ever before it takes one."""

    async def take(*_: Any) -> Any:
        pipes.say("take")
        await asyncio.Event().wait()

    setattr(operator_request_loop, "take", take)  # noqa: B010


def _more_routes(pipes: Pipes) -> None:
    """``/stuck`` ignores its cancellation; after ``/crash`` the server's loop raises, while a
    thread of the default pool hangs; ``/held`` answers once it is told to, and ``/loop`` holds the
    event loop until then; ``/fault`` raises. ``/files`` says how many files the process has open,
    and had at most when the MCP port accepted a connection; ``/reads`` the largest read of the MCP
    port, and what each of its connections has read in all; ``/tokens`` how often a token's file was
    read (``hold-token``). ``/end`` closes a listener under the
    running server (0 the console's, 1 the MCP port's), and ``/break`` its socket alone."""
    real = create_operator_app
    crashed = threading.Event()
    tick = uvicorn.Server.on_tick

    async def on_tick(self: uvicorn.Server, counter: int) -> bool:
        if crashed.is_set():
            raise RuntimeError("canary-error-text")
        return await tick(self, counter)

    uvicorn.Server.on_tick = on_tick  # type: ignore[method-assign]
    started = uvicorn.Server.startup
    servers: list[uvicorn.Server] = []

    async def startup(self: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        servers.append(self)
        await started(self, sockets)

    uvicorn.Server.startup = startup  # type: ignore[method-assign]
    files = [0]
    _at_each_connection(lambda transport: files.append(max(files.pop(), _open_files())))
    largest = [0]
    taken: dict[Any, int] = {}

    def read(connection: Any, size: int) -> None:
        largest.append(max(largest.pop(), size))
        taken[connection] = taken.get(connection, 0) + size

    _at_each_read(read)

    def create(*args: Any, **kwargs: Any) -> FastAPI:
        app = real(*args, **kwargs)

        @app.get("/stuck")
        async def stuck() -> None:
            pipes.say("stuck")
            await _ignore()

        @app.get("/loop")
        async def loop() -> None:
            pipes.ask("loop")

        @app.get("/held")
        async def held() -> dict[str, bool]:
            await asyncio.to_thread(pipes.ask, "held")
            return {"held": True}

        @app.get("/files")
        async def opened() -> dict[str, int]:
            return {"now": _open_files(), "most": files[0]}

        @app.get("/reads")
        async def reads() -> dict[str, Any]:
            return {"largest": largest[0], "taken": list(taken.values())}

        @app.get("/tokens")
        async def tokens() -> dict[str, int]:
            return {"reads": _token_reads[0]}

        @app.get("/end/{number}")
        async def end(number: int) -> None:
            servers[0].servers[number].close()

        @app.get("/break/{number}")
        async def break_(number: int) -> None:
            servers[0].servers[number].sockets[0].shutdown(socket.SHUT_RDWR)

        @app.get("/fault")
        async def fault() -> None:
            raise RuntimeError("canary-error-text")

        @app.get("/crash")
        async def crash() -> dict[str, bool]:
            asyncio.get_running_loop().run_in_executor(None, pipes.hang, "pool")
            crashed.set()
            return {"crash": True}

        return app

    setattr(console, "create_operator_app", create)  # noqa: B010


FAULTS: dict[str, Callable[[Pipes], None]] = {
    "hang-rename": lambda pipes: _patched_rename(lambda: pipes.hang("rename")),
    "hold-rename": lambda pipes: _patched_rename(lambda: pipes.ask("rename")),
    "hold-token": _token_gate,
    "hang-listdir": _listdir,
    "exit": _exit_gate,
    "early": _early,
    "unclosed": _unclosed,
    "broken-close": _broken_close,
    "routes": _more_routes,
    "narrow": _narrow,
    "hasty": _heads(1.0),
    "patient": _heads(3600.0),
    "no-request": _no_request,
}


def launch(argv: list[str]) -> int:
    netguard.install()
    connector_type, said, heard, *faults = argv
    pipes = Pipes(int(said), int(heard))
    for fault in faults:
        FAULTS[fault](pipes)
    backend = FakeBackend()
    backend.add("a", "docs/a.txt", b"synthetic", principals=["public"])

    def factory() -> FakeConnector:
        connector = Connector(
            backend,
            connector_type=connector_type,
            principal_namespaces=frozenset({connector_type}),
        )
        connector.pipes = pipes
        return connector

    return console.main([], connectors=((connector_type, factory),))


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1:]))
