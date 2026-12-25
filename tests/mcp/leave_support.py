"""A world for clients that leave (M10-16). Synthetic data only.

``create_app`` with its own connection pool behind the MCP server, the scripted engines of
``tests/api``, and a lock that holds every read of the catalog, as stalled storage or a change of
the schema would. What the database runs is read from ``pg_stat_activity``; nothing is timed.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg
from starlette.types import Receive, Scope, Send

from brain.api.app import create_app
from brain.api.snapshot import Connection
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.read_support import CountingFactory, Reads, pool_settings
from tests.api.run_support import CountingAuthenticator
from tests.api.search_support import SearchWorld, people, search_world
from tests.mcp.support import Headers, Mcp, listening, mcp_over, message, protocol_headers

_STATEMENTS = (
    "SELECT count(*), count(*) FILTER (WHERE wait_event_type = 'Lock') FROM pg_stat_activity "
    "WHERE datname = current_database() AND application_name = 'brain' AND state = 'active'"
)
"""The active statements of the service's own connections, and those that wait for a lock."""


async def eventually(condition: Any, seconds: float = 30) -> None:
    """Wait until the coroutine function ``condition`` gives true."""
    async with asyncio.timeout(seconds):
        while not await condition():
            await asyncio.sleep(0.01)


@dataclass
class Statements:
    """What PostgreSQL runs for the service, over a connection of its own, and the lock."""

    watch: psycopg.AsyncConnection[Any]
    lock: psycopg.AsyncConnection[Any]
    most: int = 0
    """The most active statements any look has found."""

    async def look(self) -> tuple[int, int]:
        """The active statements, and those that wait for a lock."""
        cursor = await self.watch.execute(_STATEMENTS)
        row = await cursor.fetchone()
        assert row is not None
        self.most = max(self.most, row[0])
        return int(row[0]), int(row[1])

    async def active(self) -> int:
        return (await self.look())[0]

    async def waiting(self) -> int:
        return (await self.look())[1]

    async def hold(self) -> None:
        await self.lock.execute("LOCK TABLE assets IN ACCESS EXCLUSIVE MODE")

    async def release(self) -> None:
        await self.lock.rollback()


class Held(CountingFactory):
    """``CountingFactory`` counts a borrow that still waits for the pool too; ``held`` does not."""

    held = 0

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[Connection]:
        async with super().__call__() as conn:
            self.held += 1
            try:
                yield conn
            finally:
                self.held -= 1


class Running:
    """Around the read API: the calls that are in it now."""

    def __init__(self, app: Any, count: list[int]) -> None:
        self.app = app
        self.count = count

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        self.count[0] += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.count[0] -= 1


@dataclass
class Leaving:
    made: SearchWorld
    mcp: Mcp
    url: str
    """The MCP server's address, on a loopback socket."""
    db: Statements
    pool: Held
    asset: str
    running: list[int]

    def arguments(self, tool: str) -> dict[str, Any]:
        return {"query": "needle"} if tool == "search" else {"asset": self.asset}

    async def arrived(self, calls: int) -> None:
        """Wait until the read API has been asked ``calls`` times."""

        async def there() -> bool:
            return len(self.mcp.asked) >= calls

        await eventually(there)

    async def waits(self, statements: int) -> None:
        """Wait until ``statements`` statements wait for the lock."""

        async def there() -> bool:
            return await self.db.waiting() >= statements

        await eventually(there)

    async def ended(self) -> None:
        """Wait until no call is in the read API and no statement is active."""

        async def over() -> bool:
            return not self.running[0] and not self.pool.held and not await self.db.active()

        await eventually(over)

    @asynccontextmanager
    async def client(
        self,
        tool: str,
        mode: str,
        arguments: dict[str, Any] | None = None,
        headers: Headers | None = None,
    ) -> AsyncIterator[asyncio.Task[httpx.Response]]:
        """A client with a connection of its own that asks, and closes it on the way out.
        ``headers`` are the caller's own, a new token of ``alice`` by default."""
        sent = arguments or self.arguments(tool)
        body = message("tools/call", {"name": tool, "arguments": sent}, mode)
        own = self.mcp.bearer() if headers is None else headers
        wire = [*protocol_headers("tools/call", tool, mode), *own]
        async with httpx.AsyncClient(timeout=None) as http:
            task = asyncio.create_task(http.post(f"{self.url}/mcp", json=body, headers=wire))
            try:
                yield task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def healthy(self) -> None:
        """One request more through the server, after which it has seen what came before."""
        async with httpx.AsyncClient() as http:
            assert (await http.get(f"{self.url}/healthz")).status_code == 200


@asynccontextmanager
async def leaving(*, title: str | None = None, **settings: Any) -> AsyncIterator[Leaving]:
    async with search_world() as made:
        source = await made.source()
        item = await made.page(source, "page", title=title)
        url = made.world.connect.url
        with tempfile.TemporaryDirectory(prefix="leave-") as name:
            fake = FakeAuthenticator()
            counting = CountingAuthenticator(fake)
            app = create_app(
                pool_settings(url, Path(name), **settings),
                {},
                authenticator=counting,
                mapping_provider=people(),
                engines=made.engines,
                store=made.world.store,
            )
            running = [0]
            app.add_middleware(Running, count=running)
            async with (
                await psycopg.AsyncConnection.connect(url, autocommit=True) as watch,
                await psycopg.AsyncConnection.connect(url) as lock,
                mcp_over(app, fake, counting) as mcp,
                listening(mcp.app) as address,
            ):
                reads = Reads(app, fake, counting)
                pool = Held(reads.config.connections)
                reads.configure(connections=pool)
                db = Statements(watch, lock)
                try:
                    yield Leaving(made, mcp, address, db, pool, str(item.asset), running)
                finally:
                    await db.release()  # else a failed test waits for the calls it left
