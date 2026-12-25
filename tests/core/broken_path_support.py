"""A path to PostgreSQL that the client gives up while the server knows nothing (M12-57).

The proxy ends the client's side of one connection at a chosen statement and keeps the server's
side open: the session, its transaction and its locks stay, as after a cut that only the client has
noticed, until :meth:`BreakingProxy.server_notices`. Everybody else goes on through the proxy.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import UUID, uuid4

from psycopg.conninfo import conninfo_to_dict

from brain.core import jobs, worker
from brain.core.db import Database
from brain.core.job_types import Job
from brain.testing.freezing_proxy import FreezingProxy
from brain.testing.postgres import with_port
from tests.core.jobs_support import FakeClock, Ticker
from tests.core.test_db_ended import database

HANG = 60.0
"""A guard against a test that would wait for ever; nothing is decided by it."""


class BreakingProxy(FreezingProxy):
    def __init__(self, host: str, port: int) -> None:
        super().__init__(host, port)
        self._at: bytes | None = None
        self._delivered = False
        self._follows: bytes | None = None
        self._followed: asyncio.StreamWriter | None = None
        self._clients: dict[asyncio.StreamWriter, asyncio.StreamWriter] = {}
        self._left: list[asyncio.StreamWriter] = []
        self.broken = asyncio.Event()

    def break_at(self, text: bytes, *, delivered: bool = False) -> None:
        """End the client's side of the connection that next sends ``text``, once. The server gets
        the statement only if ``delivered``; its answer goes nowhere."""
        self._at, self._delivered = text, delivered
        self.broken.clear()

    def follow(self, text: bytes) -> None:
        """Remember the connection that next sends ``text``, for :meth:`break_followed`."""
        self._follows, self._followed = text, None

    def break_followed(self) -> None:
        """End the client's side of that connection now, while it is idle."""
        assert self._followed is not None
        self._break(self._followed)

    def _break(self, writer: asyncio.StreamWriter) -> None:
        self._left.append(writer)
        self._clients[writer].transport.abort()
        self.broken.set()

    def server_notices(self) -> None:
        """The server gives up what the client gave up before: the sessions end."""
        for writer in self._left:
            writer.transport.abort()
        self._left.clear()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await super()._serve(reader, writer)
        self._clients[self._writers[-1]] = writer  # no pump has begun yet

    async def _pump(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, from_client: bool
    ) -> None:
        if not from_client:
            await super()._pump(reader, writer, from_client)
            return
        with suppress(ConnectionError):
            while data := await reader.read(65536):
                if self._follows is not None and self._follows in data:
                    self._follows, self._followed = None, writer
                if self._at is not None and self._at in data:
                    self._at = None
                    if self._delivered:
                        writer.write(data)
                        await writer.drain()
                    self._break(writer)
                    return
                writer.write(data)
                await writer.drain()
        if writer not in self._left:  # else the server's side stays open
            writer.close()


@asynccontextmanager
async def breaking(
    url: str, secrets: Path, size: int = 4
) -> AsyncIterator[tuple[BreakingProxy, Database]]:
    """The platform's kind of pool on the server of ``url``, through such a proxy."""
    parts = conninfo_to_dict(url)
    proxy = BreakingProxy(str(parts["host"]), int(str(parts["port"])))
    async with proxy.listening(), database(with_port(url, proxy.port), secrets, size) as used:
        yield proxy, used


class Working:
    """The real worker with one runner on ``used``, and the queue it works on. The clock and the
    heartbeats are the test's."""

    def __init__(self, used: Database) -> None:
        self._connect = used.connection
        self.clock = FakeClock()
        self.ticker = Ticker()

    async def add(self, kind: str, source: UUID | None = None) -> UUID:
        """A job that is due after those that were added before."""
        payload = {} if source is None else {"source_id": str(source), "run_id": str(uuid4())}
        async with self._connect() as conn:
            made = await jobs.enqueue(conn, kind, payload, str(uuid4()), clock=self.clock)
        self.clock.advance(1)
        return made

    async def job(self, job_id: UUID) -> Job:
        async with self._connect() as conn:
            found = await jobs.get(conn, job_id)
        assert found is not None
        return found

    async def is_now(self, job_id: UUID, state: str) -> Job:
        """Wait until the job is in ``state``; the job."""
        async with asyncio.timeout(HANG):
            while (found := await self.job(job_id)).state != state:
                await asyncio.sleep(0.01)
        return found

    def later(self) -> None:
        """Every failed job is due again."""
        self.clock.advance(3600)

    @asynccontextmanager
    async def on(self, **handlers: Callable[[Job], Awaitable[None]]) -> AsyncIterator[None]:
        stop = asyncio.Event()
        task = asyncio.create_task(
            worker.run(
                self._connect,
                handlers,
                stop,
                clock=self.clock,
                sleep=self.ticker,
                poll_seconds=0.01,
            )
        )
        try:
            yield
            stop.set()
            async with asyncio.timeout(HANG):
                await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
