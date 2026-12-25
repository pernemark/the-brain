"""A cancelled rebuild begins no further request (M12-89, ``docs/work/M12-89.md`` 4).

Its locks are nested on one connection, and a cancellation that meets the unlock of the inner one
closes it, which frees the outer one while the rebuild still unwinds. Real PostgreSQL; the client of
OpenSearch is a stand-in that keeps the indexes in memory and counts. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from brain.config import Settings
from brain.core.catalog import sources
from brain.core.content_store import ContentStore
from brain.core.engine_env import Env
from brain.search import index_mapping_policy as mapping
from brain.search import index_rebuild
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexUnavailable
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.search.locks_support import HANG, Conn, Observer, Steps, database

pytestmark = pytest.mark.anyio

ALIAS = "t-cancelled-rebuild"
OLD = mapping.generation_name(ALIAS, None, datetime(2026, 1, 1, tzinfo=UTC), "aaaaaa")
LEFTOVER = mapping.generation_name(ALIAS, None, datetime(2026, 1, 2, tzinfo=UTC), "bbbbbb")


class Client:
    """What ``rebuild`` asks of ``OpenSearchClient``. Each request suspends once; those that begin
    after the task was cancelled are kept in ``late``."""

    def __init__(self, unanswered: bool) -> None:
        self.indexes = {OLD, LEFTOVER}
        self.alias = [OLD]
        self.unanswered = unanswered  # the switch gets no answer
        self.cancelled = False
        self.begun: list[str] = []
        self.late: list[str] = []

    async def _request(self, name: str) -> None:
        self.begun.append(name)
        if self.cancelled:
            self.late.append(name)
        await asyncio.sleep(0)

    async def alias_targets(self, alias: str) -> list[str]:
        await self._request("alias_targets")
        return list(self.alias)

    async def alias_indexes(self, alias: str) -> list[str]:
        await self._request("alias_indexes")
        return sorted(self.indexes)

    async def meta(self, index: str) -> object:
        await self._request("meta")
        return mapping.index_meta(None)

    async def create_index(self, name: str, body: object, *, exists_ok: bool) -> None:
        await self._request("create_index")
        self.indexes.add(name)

    async def switch_alias(self, index: str, alias: str, held: Sequence[str]) -> None:
        await self._request("switch_alias")
        if self.unanswered:
            raise IndexUnavailable
        self.alias = [index]

    async def delete_beside(self, name: str, alias: str, held: Sequence[str]) -> None:
        await self._request("delete_beside")
        self.indexes.discard(name)

    async def delete_index(self, name: str) -> None:
        await self._request("delete_index")
        self.indexes.discard(name)

    async def refresh(self, index: str) -> None:
        await self._request("refresh")

    async def count(self, index: str, body: bytes | None = None) -> int:
        await self._request("count")
        return 0


@pytest.mark.parametrize("unanswered", [False, True], ids=["switched", "switch-unanswered"])
async def test_a_cancelled_rebuild_begins_no_further_request(
    tmp_path: Path, unanswered: bool
) -> None:
    with temporary_database(services.database_url()) as url:
        async with database(url, tmp_path, 3) as used:
            pids: list[tuple[Conn, int]] = []

            @asynccontextmanager
            async def connect() -> AsyncIterator[Conn]:
                async with used.connection() as conn:
                    pids.append((conn, conn.info.backend_pid))
                    yield conn

            async with connect() as conn:
                await sources.upsert(conn, name="s-rebuild", connector_type="fake", enabled=True)
            env = Env(
                Settings(search_index=ALIAS, search_index_replicas=0),
                connect,
                cast(ContentStore, None),  # the source has nothing to write
                lambda: datetime.now(UTC),
            )
            other = Observer(url)
            try:
                await _every_step(env, other, pids, unanswered)
            finally:
                other.close()


async def _every_step(
    env: Env, other: Observer, pids: list[tuple[Conn, int]], unanswered: bool
) -> None:
    met: set[str] = set()  # the last request begun before each cancellation
    closed = 0  # runs in which a cancellation met an unlock
    step = 0
    while True:
        step += 1
        client = Client(unanswered)
        pids.clear()

        def cut(client: Client = client) -> None:
            client.cancelled = True
            met.add(client.begun[-1] if client.begun else "")

        rebuild = index_rebuild.rebuild(
            env, None, cast(OpenSearchClient, client), lock_wait=HANG, grace=0
        )

        async def run(steps: Steps) -> None:
            await steps

        task = asyncio.create_task(run(Steps(rebuild, frozenset({step}), cut)))
        await asyncio.wait({task})
        assert task.cancelled() == client.cancelled, f"step {step}"
        assert client.late == [], f"begun after the cancellation at step {step}"
        gone = [pid for conn, pid in pids if conn.closed]
        closed += bool(gone)
        for pid in gone:
            await other.gone(pid)
        assert other.one("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'") == 0, step
        if not client.cancelled:
            break
    # It went through once, and the cancellations met each part of it.
    if unanswered:
        assert isinstance(task.exception(), IndexUnavailable)
        assert client.begun.count("delete_beside") == 2  # the leftover, then the new index
    else:
        assert task.result() is None
        assert client.indexes == set(client.alias) != {OLD}
    assert closed > 0
    assert {"alias_indexes", "create_index", "refresh", "count", "switch_alias"} <= met
    assert ("delete_beside" if unanswered else "delete_index") in met
