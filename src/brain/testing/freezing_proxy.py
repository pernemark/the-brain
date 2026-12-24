"""A TCP proxy before PostgreSQL that can freeze the path (M12-56). Loopback only.

A frozen proxy passes no byte on in either direction and keeps every socket open, as a network path
that swallows packets does: nothing is closed and nothing is refused. A connection made while it is
frozen is accepted and hears nothing. :meth:`FreezingProxy.thaw` passes on what was held, in order,
a close included, so the path is back without a byte lost.

A test chooses the moment by events: :meth:`FreezingProxy.freeze` at once,
:meth:`FreezingProxy.freeze_at` when the client next sends a given text (which is then held: the
server never gets it), and :meth:`FreezingProxy.watch` to learn that the client has sent one.
A text is found only within one read of the socket, so it must be part of one short statement.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from psycopg.conninfo import conninfo_to_dict

from brain.testing.netguard import check_conninfo
from brain.testing.postgres import with_port


class FreezingProxy:
    def __init__(self, host: str, port: int) -> None:
        self._server_address = (host, port)
        self._open = asyncio.Event()
        self._open.set()
        self._watches: list[tuple[bytes, asyncio.Event, bool]] = []
        self._pumps: set[asyncio.Task[None]] = set()
        self._writers: list[asyncio.StreamWriter] = []
        self.port = 0

    def freeze(self) -> None:
        self._open.clear()

    def thaw(self) -> None:
        self._open.set()

    def watch(self, text: bytes) -> asyncio.Event:
        """Set when the client next sends ``text``, held or passed on."""
        seen = asyncio.Event()
        self._watches.append((text, seen, False))
        return seen

    def freeze_at(self, text: bytes) -> asyncio.Event:
        """Freeze when the client next sends ``text``; the event is set at that moment."""
        seen = asyncio.Event()
        self._watches.append((text, seen, True))
        return seen

    def _sent(self, data: bytes) -> None:
        for watched in list(self._watches):
            text, seen, freezes = watched
            if text in data:
                self._watches.remove(watched)
                if freezes:
                    self.freeze()
                seen.set()

    async def _pump(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, from_client: bool
    ) -> None:
        with suppress(ConnectionError):
            while data := await reader.read(65536):
                if from_client:
                    self._sent(data)
                await self._open.wait()
                writer.write(data)
                await writer.drain()
        await self._open.wait()  # a close is not passed on while the path is frozen either
        writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection(*self._server_address)
        self._writers += [writer, up_writer]
        for pump in (
            self._pump(reader, up_writer, True),
            self._pump(up_reader, writer, False),
        ):
            task = asyncio.create_task(pump)
            self._pumps.add(task)
            task.add_done_callback(self._pumps.discard)

    @asynccontextmanager
    async def listening(self) -> AsyncIterator[None]:
        # On the server's own loopback address, so that only the port of its URL changes.
        server = await asyncio.start_server(self._serve, self._server_address[0], 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield
        finally:
            server.close()
            pumps = list(self._pumps)
            for task in pumps:
                task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            for writer in self._writers:
                writer.transport.abort()
            await server.wait_closed()


@asynccontextmanager
async def freezing_proxy(url: str) -> AsyncIterator[tuple[FreezingProxy, str]]:
    """A proxy before the PostgreSQL server of ``url`` (a test fixture's URL, on TCP), and
    ``url`` through it."""
    parts = conninfo_to_dict(check_conninfo(url))
    proxy = FreezingProxy(str(parts["host"]), int(str(parts["port"])))
    async with proxy.listening():
        yield proxy, with_port(url, proxy.port)
