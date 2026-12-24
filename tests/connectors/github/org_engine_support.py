"""The rig of the GitHub engine tests (M05-6 decision 6): real PostgreSQL, the synthetic
organisation and the real sync and reconcile handlers.

The engine obtains connectors through the process-wide registry. :func:`register_once` registers
``"github"`` with the connector's own factory once per test process, and fails when the type is
registered by anyone else. The source is created through ``catalog.sources.upsert`` and its token
bound through the operator path ("Connector items" rule 19). Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.github import connector as github
from brain.core import connector_api, engine_source
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_api import Fetcher
from brain.core.engine_env import Env
from brain.core.secret_binding_policy import config_digest
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.fake_fetch import FAKE_PUBLIC_ADDRESS, replay_fetcher
from brain.testing.fake_git import Content, local_mirrors
from tests.connectors.github.app_support import KEY_NAME, default_pem, sync_app_config
from tests.connectors.github.kit_scenario import token_settings
from tests.connectors.github.org_fake import GitHubModel, OrgTransport
from tests.connectors.github.org_git import Remotes, build
from tests.connectors.github.rest_support import SECRET_NAME, TOKEN
from tests.core.engine_support import Rig, StepClock
from tests.permissions.support import scope, user

MAX_MIRROR_BYTES = 1 << 20  # the store's smallest bound
_registered: list[bool] = []


def register_once() -> None:
    if _registered:
        return
    if "github" in connector_api.registered_types():
        pytest.fail("github is already registered with another factory in this process")
    connector_api.register("github", github.factory)
    _registered.append(True)


class OrgRig(Rig):
    """``Rig`` (its sync, reconcile and row helpers) over the synthetic organisation."""

    model: GitHubModel
    remotes: Remotes
    transport: OrgTransport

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

    async def live(self, prefix: str = "") -> set[str]:
        found = await self.rows(
            "SELECT external_id FROM assets WHERE deleted_at IS NULL AND source_id = %s",
            self.source_id,
        )
        return {row[0] for row in found if row[0].startswith(prefix)}


@asynccontextmanager
async def org_rig(
    url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app: bool = False,
    only: Collection[int] | None = None,
    model: GitHubModel | None = None,
    files: Mapping[str, dict[bytes, Content]] | None = None,
) -> AsyncIterator[OrgRig]:
    """The rig with a personal token, or with ``app`` with a GitHub App installation; with
    ``only``, over those repositories alone. ``model`` and ``files`` (``org_git.build``) give the
    organisation and its repositories' content instead of the made-up ones."""
    register_once()
    secrets, repositories, mirrors = (tmp_path / n for n in ("secrets", "remotes", "mirrors"))
    for directory in (secrets, repositories, mirrors):
        directory.mkdir(parents=True)
    secret, value = (KEY_NAME, default_pem()) if app else (SECRET_NAME, TOKEN)
    config = sync_app_config(token_settings()) if app else token_settings()
    (secrets / secret).write_text(value, encoding="utf-8")
    model = GitHubModel() if model is None else model
    if only is not None:
        model.repos = {number: model.repos[number] for number in only}
    remotes = await build(model, repositories, files)
    transport = OrgTransport(model)

    def fetcher(_: Settings, source_id: UUID) -> Fetcher:
        answers = {"api.github.com": (FAKE_PUBLIC_ADDRESS,)}
        return replay_fetcher(transport, source_id=source_id, answers=answers)

    def store_of(settings: Settings, source_id: UUID, _: Fetcher) -> Any:
        return local_mirrors(
            source_id, mirrors, remotes.urls, git_max_mirror_bytes=settings.git_max_mirror_bytes
        )

    monkeypatch.setattr(engine_source, "fetcher_factory", fetcher)
    monkeypatch.setattr(engine_source, "mirrors_factory", store_of)
    settings = Settings(secrets_dir=secrets, git_max_mirror_bytes=MAX_MIRROR_BYTES)
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        url, min_size=1, max_size=8, timeout=10, open=False
    )
    await pool.open(wait=True)
    try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            created = await sources.upsert(
                conn,
                name=f"github-{uuid4().hex[:8]}",
                connector_type="github",
                config=config,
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
        clock = StepClock()
        env = Env(settings, pool.connection, store, clock)
        rig = OrgRig(
            url,
            settings,
            pool,
            store,
            cast(Any, None),
            cast(Any, None),
            clock,
            "github",
            created.id,
            env,
        )
        rig.model, rig.remotes, rig.transport = model, remotes, transport
        yield rig
    finally:
        await pool.close()
