"""The real engine over a ``files`` source (``docs/work/M04-8.md`` criterion 4 (a) to (d)).

Real PostgreSQL (a database of the test's own), the fake content store, ``brain.core.ingest`` and
``brain.core.reconcile`` with the real ``FileShareConnector``. ``files`` is registered in a
test-local registry that the engine's ``connector_api.get`` reads (the process-wide registry is
not touched). Synthetic trees only; the principal host is under ``.test``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.files import connector
from brain.core import connector_api
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.testing.fake_connector import FakeBackend
from brain.testing.fake_content_store import FakeContentStore
from tests.connectors.files.support import BASE_URL
from tests.core.engine_support import HookedConnector, Rig, StepClock

HOST = "engine.test"
AConn = psycopg.AsyncConnection[Any]


def register(
    monkeypatch: pytest.MonkeyPatch, factory: Callable[[], connector_api.Connector]
) -> None:
    registry = connector_api.Registry()
    registry.register(connector.CONNECTOR_TYPE, factory)
    monkeypatch.setattr(connector_api, "get", registry.get)


@asynccontextmanager
async def files_rig(
    url: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    factory: Callable[[], connector_api.Connector] = connector.factory,
    allow: bool = True,
) -> AsyncIterator[Rig]:
    """The rig of a ``files`` source of ``root``; with ``allow`` the operator's local roots
    (``BRAIN_LOCAL_ROOTS``) list ``root`` itself, without it they are unset (none allowed)."""
    register(monkeypatch, factory)
    pool: AsyncConnectionPool[AConn] = AsyncConnectionPool(
        url, min_size=1, max_size=4, timeout=10, open=False
    )
    await pool.open(wait=True)
    try:
        settings = Settings.model_validate(
            {"database_pool_max": 4, "local_roots": [str(root)] if allow else []}
        )
        config = {
            "backend": "local",
            "root": str(root),
            "base_url": BASE_URL,
            "principal_host": HOST,
        }
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            created = await sources.upsert(
                conn, name="files-engine", connector_type="files", config=config
            )
        store = FakeContentStore(pool.connection)
        clock = StepClock()
        unused = HookedConnector(FakeBackend(), connector_type="unused")
        env = Env(settings, pool.connection, store, clock)
        yield Rig(
            url, settings, pool, store, FakeBackend(), unused, clock, "files", created.id, env
        )
    finally:
        await pool.close()


async def kinds(rig: Rig, ext: str) -> list[str]:
    return [kind for kind, _ in await rig.changes(ext)]


async def replayed(rig: Rig) -> int:
    return sum(int(counts.get("replayed", 0)) for _, _, counts in await rig.runs())
