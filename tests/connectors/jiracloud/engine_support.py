"""The rig of the Jira Cloud engine tests (M06-12): real PostgreSQL, the stateful site and the real
sync and reconcile handlers. Synthetic.

The factory and the registration are M06-13's, so the test registers ``"jiracloud"`` in the
process-wide registry itself, once per process, over the clock of the test that is running.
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
from brain.connectors.jiracloud.connector import JiraCloudConnector
from brain.core import connector_api, engine_source
from brain.core.catalog import secret_bindings, sources
from brain.core.engine_env import Env
from brain.core.secret_binding_policy import config_digest
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.fake_fetch import replay_fetcher
from tests.core.engine_support import Rig, StepClock
from tests.permissions.support import scope, user

from .site import ANSWERS, TOKEN, CloudTransport, Site, config, small_site, transport

_running: list[Callable[[], datetime]] = []
_registered: list[bool] = []


def _factory() -> JiraCloudConnector:
    return JiraCloudConnector(_running[-1] if _running else StepClock())


def register_once() -> None:
    if _registered:
        return
    if "jiracloud" in connector_api.registered_types():
        pytest.fail("jiracloud is already registered with another factory in this process")
    connector_api.register("jiracloud", _factory)
    _registered.append(True)


class SiteRig(Rig):
    """``Rig`` (its sync, reconcile and row helpers) over the stateful site."""

    model: Site
    wire: CloudTransport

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


@asynccontextmanager
async def site_rig(
    url: str, secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SiteRig]:
    register_once()
    clock = StepClock()
    site = small_site()
    wire = transport(site)
    (secrets_dir / "jira_token").write_text(TOKEN)
    monkeypatch.setattr(
        engine_source,
        "fetcher_factory",
        lambda settings, source_id: replay_fetcher(wire, source_id=source_id, answers=ANSWERS),
    )
    settings = Settings(secrets_dir=secrets_dir)
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        url, min_size=1, max_size=8, timeout=10, open=False
    )
    await pool.open(wait=True)
    _running.append(clock)
    try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            created = await sources.upsert(
                conn,
                name=f"tracker-{uuid4().hex[:8]}",
                connector_type="jiracloud",
                config=config("ALPHA", "BETA"),
                schedule="*/5 * * * *",
                reconcile_schedule="0 3 * * *",
            )
            await secret_bindings.bind(
                conn,
                created.id,
                ["jira_token"],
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
            "jiracloud",
            created.id,
            env,
        )
        rig.model, rig.wire = site, wire
        yield rig
    finally:
        _running.pop()
        await pool.close()
