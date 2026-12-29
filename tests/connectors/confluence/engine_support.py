"""The rig of the Confluence engine tests (M06-3 decision 5): real PostgreSQL, the stateful site
and the real sync and reconcile handlers. Synthetic.

The engine obtains connectors through the process-wide registry. ``register_once`` registers
``"confluence"`` once per test process, with a factory that builds the connector over the reads and
clock of the test that is running, and fails when the type is registered by anyone else. The source
is created through ``catalog.sources.upsert`` and its token bound through the operator path
("Connector items" rule 19).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.confluence.access_reads import PermissionReads
from brain.connectors.confluence.connector import UNDOCUMENTED, ConfluenceConnector
from brain.connectors.confluence.space_reads import DocumentedReads
from brain.core import connector_api, engine_source
from brain.core.catalog import secret_bindings, sources
from brain.core.engine_env import Env
from brain.core.secret_binding_policy import config_digest
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.fake_fetch import FAKE_PUBLIC_ADDRESS, replay_fetcher
from tests.core.engine_support import Rig, StepClock
from tests.permissions.support import scope, user

from .model import LiveTransport, Model, SiteReads, live, never_sleep, small_site
from .password_site import PasswordLive
from .server import TOKEN, config

_running: list[tuple[PermissionReads, Callable[[], datetime]]] = []
_registered: list[bool] = []
USERNAME = "CONF-CANARY-200-bot"


def _factory() -> ConfluenceConnector:
    if not _running:
        return ConfluenceConnector(SiteReads(StepClock()), StepClock())
    reads, clock = _running[-1]
    return ConfluenceConnector(reads, clock, never_sleep)


def register_once() -> None:
    if _registered:
        return
    if "confluence" in connector_api.registered_types():
        pytest.fail("confluence is already registered with another factory in this process")
    connector_api.register("confluence", _factory)
    _registered.append(True)


class SiteRig(Rig):
    """``Rig`` (its sync, reconcile and row helpers) over the stateful site."""

    model: Model
    reads: SiteReads
    transport: LiveTransport

    async def visible(self, ext: str, *principals: str) -> bool:
        """Whether a subject holding ``principals`` may see the asset (``brain.permissions``)."""
        asset_id = (await self.asset(ext))[0]
        subject = user("alice", *principals)
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            decision = await evaluator.decide(
                conn,
                subject,
                scope(self.source_id, principals=subject),
                asset_id,
                freshness=Freshness(30 * 86_400),
            )
        return decision.visible

    async def collection_of(self, ext: str) -> str:
        return str(
            await self.one(
                "SELECT c.external_id FROM assets a JOIN collections c ON c.id = a.collection_id "
                "WHERE a.source_id = %s AND a.external_id = %s",
                self.source_id,
                ext,
            )
        )


@asynccontextmanager
async def site_rig(
    url: str,
    secrets_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: Callable[[Callable[[], datetime]], Model] = small_site,
    documented: bool = False,
    password: bool = False,
) -> AsyncIterator[SiteRig]:
    """``content`` builds the site from the rig's clock. ``documented``: the connector has the
    factory's own reads, and ``rig.reads`` is not asked. ``password``: the source signs in with a
    user name and a password (M06-18)."""
    register_once()
    clock = StepClock()
    site = content(clock)
    reads = SiteReads(clock)
    transport = PasswordLive([], model=site) if password else live(site)
    secret = "confluence_password" if password else "confluence_token"
    (secrets_dir / secret).write_text(TOKEN)
    monkeypatch.setattr(
        engine_source,
        "fetcher_factory",
        lambda settings, source_id: replay_fetcher(
            transport,
            source_id=source_id,
            answers={"wiki.example.test": (FAKE_PUBLIC_ADDRESS,)},
        ),
    )
    settings = Settings(secrets_dir=secrets_dir)
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        url, min_size=1, max_size=8, timeout=10, open=False
    )
    await pool.open(wait=True)
    _running.append((DocumentedReads(UNDOCUMENTED) if documented else reads, clock))
    try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            raw = config(*site.configured)
            if password:
                del raw["token_ref"]
                raw.update(username=USERNAME, password_ref=secret)
            created = await sources.upsert(
                conn,
                name=f"wiki-{uuid4().hex[:8]}",
                connector_type="confluence",
                config=raw,
                schedule="*/5 * * * *",
                reconcile_schedule="0 3 * * *",
            )
            await secret_bindings.bind(
                conn,
                created.id,
                [secret],
                expected_config_digest=config_digest(created.connector_type, created.config),
                settings_named=None,
            )
        store = FakeContentStore(pool.connection)
        env = Env(settings, pool.connection, store, clock)
        rig = SiteRig(
            url,
            settings,
            pool,
            store,
            cast(Any, None),
            cast(Any, None),
            clock,
            "confluence",
            created.id,
            env,
        )
        rig.model, rig.reads, rig.transport = site, reads, transport
        yield rig
    finally:
        _running.pop()
        await pool.close()
