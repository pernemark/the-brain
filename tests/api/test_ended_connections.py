"""The first request after every session of the API's pool was ended is answered (M12-86
criterion 4, ``docs/work/M12-86.md``). Real PostgreSQL, the app's own pool; synthetic data only.
"""

from __future__ import annotations

import asyncio
import select
from pathlib import Path

import psycopg
import pytest

from brain.api.app import create_app
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.item_support import READERS, item_world
from tests.api.read_support import Reads, pool_settings
from tests.api.run_support import CountingAuthenticator

pytestmark = pytest.mark.anyio

POOL = 3
HANG = 60.0


async def _end_every_session(reads: Reads, url: str) -> None:
    """Use every connection of the app's pool, end their sessions, and wait until each socket
    shows it."""
    together = asyncio.Barrier(POOL)
    sockets: list[int] = []

    async def use() -> None:
        async with reads.config.connections() as conn:
            await conn.execute("SELECT 1")
            sockets.append(conn.fileno())
            await together.wait()

    async with asyncio.timeout(HANG), asyncio.TaskGroup() as tasks:
        for _ in range(POOL):
            tasks.create_task(use())
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity"
            " WHERE datname = current_database() AND application_name = 'brain'"
        )
        counted = await cursor.fetchone()  # can count one its client has just closed
        assert counted is not None
        assert counted[0] >= POOL
    waiting = select.poll()
    for found in sockets:
        waiting.register(found, select.POLLRDHUP)
    async with asyncio.timeout(HANG):
        while len(waiting.poll(0)) < POOL:
            await asyncio.sleep(0.005)


async def test_the_first_request_after_every_session_ended_is_answered(
    db_url: str, tmp_path: Path
) -> None:
    async with item_world(db_url) as world:
        item = await world.item()
        fake = FakeAuthenticator()
        counting = CountingAuthenticator(fake)
        app = create_app(
            pool_settings(
                db_url,
                tmp_path,
                database_pool_min=POOL,
                database_pool_max=POOL,
                database_connect_timeout=30,
            ),
            {},
            authenticator=counting,
            mapping_provider=FakeMappingProvider(direct={"alice": [READERS]}),
            store=world.store,
        )
        async with app.router.lifespan_context(app):
            reads = Reads(app, fake, counting)
            token = reads.token("user", "alice")
            for path in (f"/read/{item.asset}", f"/related/{item.asset}"):
                await _end_every_session(reads, db_url)
                response = await reads.get(path, token)
                assert response.status_code == 200, (path, response.text)
