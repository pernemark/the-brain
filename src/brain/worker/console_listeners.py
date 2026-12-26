"""The two listeners of the console's process (``docs/work/M13-36.md``): the console's port, and,
when ``BRAIN_OPERATOR_MCP_HTTP_PORT`` is set, a port of its own for the operator MCP server.

Both are listeners of one uvicorn server, so they stop accepting together, the requests under way at
both have one grace at the same time, and the app's lifespan ends after both. The settings and the
protocol of the MCP port are its own.

**Which paths.** The console's port has no ``/mcp``, and the MCP port has nothing else. What a port
does not have is, for the app, a path that nobody has: the 404 is the app's own, with its headers,
the request's id and the record, and nothing of the request is read. Which port it was is known from
the listener, never from what the request says.

**The MCP port is for anybody who can reach it,** before a token is looked at. So the bound on it
holds before anything is read (:class:`_McpProtocol`): :data:`CONNECTIONS` are open, one more is
closed at once. :data:`BACKLOG` belongs to it: asyncio accepts up to that many connections in one
round of the event loop, before anything else has its turn. A connection serves one request, and its
head has to be there within :data:`HEAD_SECONDS`, so that silent ones give their places back. What
one connection may cost before its token is looked at is bounded by ``brain.core.http_reads``.

The console's port has no bound: a person and a flood look the same there
(``docs/work/M13-36.md`` decision 8).
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Callable
from typing import Any, Final

import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

import brain.core.h11_patterns  # noqa: F401
from brain.core.http_reads import HEAD_BYTES, ReadsOnDemand

MCP_PATH: Final = "/mcp"
NOWHERE: Final = "/mcp/none"
"""What a request asks for whose port does not have its path: no route has it."""
CONNECTIONS: Final = 64
"""Four for each of the requests that the edge of the MCP server holds at once."""
BACKLOG: Final = 16
HEAD_SECONDS: Final = 10.0
WARN_SECONDS: Final = 60.0
FULL: Final = "operator mcp connections refused"

CONSOLE: Final = "listener"
MCP: Final = "mcp_listener"

_log = logging.getLogger("brain.worker.console")


class ListenerRefused(Exception):
    """An address cannot be listened on: ``code`` is :data:`CONSOLE` or :data:`MCP`. Fixed text."""

    def __init__(self, code: str) -> None:
        super().__init__("an address cannot be listened on")
        self.code = code


class ListenerEnded(Exception):
    """A listener has ended while the process serves. Fixed text."""


def _with_paths(app: ASGIApp, has: Callable[[str], bool]) -> ASGIApp:
    async def ported(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan" and not has(scope["path"]):
            scope = {**scope, "path": NOWHERE, "raw_path": NOWHERE.encode("ascii")}
        await app(scope, receive, send)

    return ported


def without_mcp(app: ASGIApp) -> ASGIApp:
    """``app`` as the console's port has it. Nothing of the console begins with ``/mcp``, so no
    spelling that a route takes for that path comes through."""
    return _with_paths(app, lambda path: not path.startswith(MCP_PATH))


def only_mcp(app: ASGIApp) -> ASGIApp:
    """``app`` as the MCP port has it."""
    return _with_paths(app, lambda path: path == MCP_PATH)


class _Places:
    """The connections that are open at the MCP port."""

    def __init__(self) -> None:
        self._taken = 0
        self._warned: float | None = None

    def take(self, now: float) -> bool:
        if self._taken < CONNECTIONS:
            self._taken += 1
            return True
        if self._warned is None or now - self._warned >= WARN_SECONDS:
            self._warned = now
            fields = {"connections": CONNECTIONS}
            _log.warning(FULL, extra={"fields": fields})
        return False

    def give_back(self) -> None:
        self._taken -= 1


class _McpProtocol(ReadsOnDemand):
    """One connection to the MCP port. That it serves one request only is a setting
    (:func:`mcp_config`)."""

    def __init__(self, places: _Places, **uvicorns: Any) -> None:
        super().__init__(**uvicorns)
        self._places = places
        self._head: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        if not self._places.take(self.loop.time()):
            transport.abort()  # before the transport reads
            return
        self._head = self.loop.call_later(HEAD_SECONDS, transport.abort)
        super().connection_made(transport)

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        if self.cycle is not None and self._head is not None:  # the head is there
            self._head.cancel()

    def connection_lost(self, exc: Exception | None) -> None:
        if self._head is None:
            return  # it never had a place
        self._head.cancel()
        self._places.give_back()
        super().connection_lost(exc)


def mcp_config(app: ASGIApp, port: int, options: dict[str, Any]) -> uvicorn.Config:
    """The settings of the MCP port: ``options`` are those of the console's."""
    return uvicorn.Config(
        only_mcp(app),
        **{
            **options,
            "port": port,
            "http": ReadsOnDemand,  # ``ConsoleServer`` makes it, as :class:`_McpProtocol`
            "backlog": BACKLOG,
            "lifespan": "off",  # it is the server's, and the console's port has begun it
            "h11_max_incomplete_event_size": HEAD_BYTES,
            "limit_connection_max_age": 0,  # each answer is the last of its connection and says so
        },
    )


async def _listening(config: uvicorn.Config, code: str) -> list[socket.socket]:
    """The sockets of ``config``, one for each address of its host, bound and listening."""
    loop = asyncio.get_running_loop()
    opened: list[socket.socket] = []
    try:
        # asyncio's own way to bind, without a listener; uvicorn takes sockets only.
        binder = await loop.create_server(
            asyncio.Protocol, config.host, config.port, start_serving=False
        )
        try:
            opened = [each.dup() for each in binder.sockets]
        finally:
            binder.close()
        for each in opened:
            each.listen(config.backlog)
    except OSError as error:
        for each in opened:
            each.close()
        fields = {"code": code, "error": type(error).__name__, "errno": error.errno}
        _log.error("address not listened on", extra={"fields": fields})
        raise ListenerRefused(code) from None
    return opened


class ConsoleServer(uvicorn.Server):
    """uvicorn's server with a second listener, for ``mcp``. ``serve`` raises
    :class:`ListenerRefused` before anything has begun, and :class:`ListenerEnded` when one of the
    two has ended by itself: the health check asks the console's port alone, so nobody would notice.

    ``stopping`` is called when it begins to stop: from then on the end has a limit."""

    def __init__(
        self, console: uvicorn.Config, mcp: uvicorn.Config | None, stopping: Callable[[], None]
    ) -> None:
        super().__init__(console)
        self._mcp = mcp
        self._stopping = stopping
        self._listening: list[socket.socket] = []

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        console = await _listening(self.config, CONSOLE)
        self._listening = list(console)
        mcp = [] if self._mcp is None else await _listening(self._mcp, MCP)
        self._listening += mcp
        await super().startup(console)
        if self._mcp is not None:
            await self._serve_mcp(self._mcp, mcp)
        fields = {"port": self.config.port, "mcp_port": self._mcp.port if self._mcp else None}
        _log.info("console_listening", extra={"fields": fields})

    async def _serve_mcp(self, config: uvicorn.Config, sockets: list[socket.socket]) -> None:
        loop = asyncio.get_running_loop()
        places = _Places()
        config.load()

        def protocol() -> asyncio.Protocol:
            return _McpProtocol(
                places,
                config=config,
                server_state=self.server_state,
                app_state=self.lifespan.state,
                _loop=loop,
            )

        for each in sockets:
            # What the server stops, both listeners at once, is this list.
            self.servers.append(
                await loop.create_server(protocol, sock=each, backlog=config.backlog)
            )

    async def on_tick(self, counter: int) -> bool:
        for each in self._listening:
            closed = each.fileno() < 0
            if closed or not each.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
                raise ListenerEnded
        return await super().on_tick(counter)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._stopping()
        await super().shutdown(sockets)
