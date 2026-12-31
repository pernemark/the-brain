"""The rig of the Jira Cloud engine tests (M06-12): real PostgreSQL, the stateful site and the real
sync and reconcile handlers. Synthetic.

The engine obtains connectors through the process-wide registry. The rig registers the package's
own factory when nothing has, and gives its ``platform_clock`` the clock of the running test.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.jiracloud import connector as connector_module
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


def register_once() -> None:
    if "jiracloud" not in connector_api.registered_types():
        connector_api.register("jiracloud", connector_module.factory)


class SiteRig(Rig):
    """``Rig`` (its sync, reconcile and row helpers) over the stateful site."""

    model: Site
    wire: CloudTransport

    async def visible(self, ext: str, *principals: str, later: timedelta = timedelta(0)) -> bool:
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
                clock=lambda: datetime.now(UTC) + later,
            )
        return decision.visible


@asynccontextmanager
async def site_rig(
    url: str,
    secrets_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[str, ...] = ("ALPHA", "BETA"),
) -> AsyncIterator[SiteRig]:
    register_once()
    clock = StepClock()
    monkeypatch.setattr(connector_module, "platform_clock", clock)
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
    try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            created = await sources.upsert(
                conn,
                name=f"tracker-{uuid4().hex[:8]}",
                connector_type="jiracloud",
                config=config(*keys),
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
        await pool.close()
