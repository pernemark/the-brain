"""Helpers of the M12-53 tests: a replay site that changes while it is read, and the engine over it.

``ChangingTransport`` serves the pages of ``crawl_support``, can fail for an address or a whole host
and runs an action just before it answers an address. ``Engine`` runs the real ``sync`` and
``reconcile`` handlers on real PostgreSQL with that site, a fake clock for every wait and a fake
content store. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.web.connector import WebConnector
from brain.core import connector_api, engine_source, ingest, reconcile
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.fetch_adapters import Hop
from brain.permissions import views
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.fake_fetch import Replayed
from tests.core.engine_support import StepClock, make_job
from tests.permissions.support import scope, user

from .crawl_support import SITE, Page, SiteTransport, Web, settings_with, web
from .site_support import index, urlset

OTHER = "https://other.test"
BOTH = [{"host": "site.test"}, {"host": "other.test"}]


@dataclass
class ChangingTransport(SiteTransport):
    """``failing`` maps an address, or a whole host, to the reason of its ``FetchFailed``;
    ``before`` holds what happens once, just before an address is answered."""

    failing: dict[str, str] = field(default_factory=dict)
    before: dict[str, Callable[[], None]] = field(default_factory=dict)

    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        action = self.before.pop(url, None)
        if action is not None:
            action()
        reason = self.failing.get(url) or self.failing.get(hop.url.host)
        if reason is not None:
            self.asked.append(hop)
            raise connector_api.FetchFailed(reason)
        return await super().send(hop)


def changing(w: Web) -> ChangingTransport:
    assert isinstance(w.transport, ChangingTransport)
    return w.transport


def path_of(external_id: str) -> str:
    """``/a`` for a page of ``SITE``; the whole address for another host's."""
    return external_id.removeprefix(SITE)


def addressed(pages: Mapping[str, Page]) -> dict[str, Page]:
    """``pages`` by address; a path is one of ``SITE``."""
    return {(SITE + path if path.startswith("/") else path): page for path, page in pages.items()}


def sitemap(*paths: str) -> Page:
    body = urlset(*(f"{SITE}{path}" for path in paths))
    return Page(200, (("Content-Type", "application/xml"),), body.encode())


def sitemap_index(*paths: str) -> Page:
    body = index(*(f"{SITE}{path}" for path in paths))
    return Page(200, (("Content-Type", "application/xml"),), body.encode())


@dataclass
class Engine:
    """One web source on real PostgreSQL. ``paths`` and ``shown`` name pages as ``path_of``."""

    url: str
    env: Env
    w: Web
    source_id: UUID
    shuffles: list[int] = field(default_factory=list)

    async def configure(self, **config: Any) -> None:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            row = await sources.get(conn, self.source_id)
            assert row is not None
            await sources.upsert(
                conn, name=row.name, connector_type="web", config=dict(row.config) | config
            )

    async def sync(self) -> None:
        await ingest.sync(self.env, make_job("sync", self.source_id))

    async def reconcile(self) -> None:
        await reconcile.reconcile(self.env, make_job("reconcile", self.source_id))

    async def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(query.encode(), params)
            return [tuple(row) for row in await cursor.fetchall()]

    async def assets(self) -> dict[str, dict[str, Any]]:
        """Every live page: its id, revision, evidence and when that was read."""
        found = await self.rows(
            "SELECT a.external_id, a.id, r.source_revision, e.status, e.read_at FROM assets a "
            "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
            "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL",
            self.source_id,
        )
        names = ("id", "revision", "evidence", "read_at")
        return {path_of(row[0]): dict(zip(names, row[1:], strict=True)) for row in found}

    async def live(self) -> set[str]:
        return set(await self.assets())

    async def shown(self) -> set[str]:
        """What a reader without any principal of the source sees (``brain.permissions``)."""
        subject = user("m1253-reader")
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            found = await views.visible_assets(
                conn,
                subject,
                scope(self.source_id, principals=subject),
                self.source_id,
                limit=1000,
                freshness=Freshness(86_400),
            )
        return {path_of(asset.canonical_url or "") for asset in found}

    async def read_since(self, moment: datetime) -> set[str]:
        """The live pages whose evidence was read after ``moment``."""
        return {path for path, one in (await self.assets()).items() if one["read_at"] > moment}

    async def change_log(self) -> list[tuple[Any, ...]]:
        return await self.rows(
            "SELECT a.external_id, c.kind FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
            "WHERE a.source_id = %s ORDER BY c.seq",
            self.source_id,
        )

    def put(self, pages: Mapping[str, Page]) -> None:
        self.w.transport.pages.update(addressed(pages))

    def asked_by(self) -> list[str]:
        """The pages asked for since the last call, in order, without robots.txt."""
        found = [path_of(url) for url in self.w.asked() if not url.endswith("/robots.txt")]
        self.w.reset_requests()
        return found


Start = Callable[..., AbstractAsyncContextManager[Engine]]  # ``engine`` over the test database


@asynccontextmanager
async def engine(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    pages: Mapping[str, Page],
    config: Mapping[str, Any] | None = None,
    *,
    shuffle: Callable[[list[str]], None] = lambda ids: None,
    robots: bool = True,
    **settings: Any,
) -> AsyncIterator[Engine]:
    """``pages`` by path (``/a``) or whole address, and their source in the database at ``url``."""
    served = addressed(pages)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        name = f"m1253-{id(served)}-{datetime.now().timestamp()}"
        stored = settings_with(config)
        created = await sources.upsert(conn, name=name, connector_type="web", config=stored)
    w = web(served, config, source_id=created.id, robots=robots, transport_type=ChangingTransport)
    now = StepClock()

    def build() -> WebConnector:
        return WebConnector(
            clock=w.clock.clock, sleep=w.clock.sleep, wall_clock=now, shuffle=shuffle
        )

    registry = connector_api.Registry()
    registry.register("web", build)
    monkeypatch.setattr(engine_source, "connector_for", lambda row: registry.get("web")())
    monkeypatch.setattr(engine_source, "fetcher_factory", lambda settings, one: w.source.fetcher)
    pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]] = AsyncConnectionPool(
        url, min_size=1, max_size=4, timeout=10, open=False
    )
    await pool.open(wait=True)
    try:
        store = FakeContentStore(pool.connection)
        env = Env(Settings.model_validate(settings), pool.connection, store, now)
        yield Engine(url, env, w, created.id)
    finally:
        await pool.close()
