"""A GitHub source on real PostgreSQL for the M05-12 cycle tests: the engine's ``sync`` and
``reconcile`` over the real mirror store's local transport and a replayed API, with the test
secret bound (connector-items rule 19). The connector is registered in a registry of the test's
own. Synthetic data only."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import cast
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.github import GitHubClient, GitHubConnector
from brain.core import connector_api, engine_source
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, Registry, Source
from brain.core.engine_env import Env
from brain.core.fetch_adapters import Hop
from brain.core.secret_binding_policy import config_digest
from brain.testing.fake_connector import FakeBackend
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport, replay_fetcher
from brain.testing.fake_git import local_mirrors
from tests.connectors.github.git_support import git_url, name_of, served
from tests.connectors.github.rest_support import SECRET_NAME, TOKEN, Clock, answer, ok
from tests.connectors.github.sync_support import (
    API,
    collaborator,
    collaborators_url,
    config,
    org_object,
    org_url,
    record,
    teams_url,
    tree_url,
)
from tests.core.engine_support import HookedConnector, Rig, StepClock

REPO = 1001
MANY = 1000


class Spied(GitHubConnector):
    """The real connector, recording every change it returns."""

    reported: list[Change]

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        self.reported += batch.changes
        return batch


@dataclass
class Cycle:
    rig: Rig
    spied: Spied
    remote: Path
    transport: CycleTransport
    heads: list[str] = field(default_factory=list)

    def default_branch(self, branch: str) -> None:
        """Switch the repository's default branch at the source's API."""
        self.transport.exchanges[:] = exchanges(branch).exchanges
        self.transport.branch = branch

    def point(self, head: str | None) -> None:
        """Push (or force-push, or delete) ``main`` at the source."""
        args = ["update-ref", "-d", "refs/heads/main"]
        if head is not None:
            args = ["update-ref", "refs/heads/main", head]
        env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.remote)}
        command = ["/usr/bin/git", f"--git-dir={self.remote}", *args]
        subprocess.run(command, env=env, capture_output=True, check=True)

    async def keys(self, external_id: str) -> list[str]:
        return [key for _, key in await self.rig.changes(external_id)]

    async def passes(self, external_id: str, head: str | None) -> None:
        """Point the source at ``head``, sync, and check criterion 5 for the item: a new row
        under the reported key, which was not logged before; then an unchanged run adds none."""
        self.point(head)
        before = await self.keys(external_id)
        self.spied.reported.clear()
        await self.rig.sync()
        reported = [c.change_key for c in self.spied.reported if c.external_id == external_id]
        assert len(reported) == 1, reported
        assert reported[0] not in before, "the key was already logged on the asset"
        after = await self.keys(external_id)
        assert after == [*before, reported[0]]
        await self.rig.sync()
        assert await self.keys(external_id) == after

    async def deleted(self, external_id: str) -> bool:
        return bool((await self.rig.asset(external_id))[2])

    async def holds(self, external_id: str, content: bytes) -> bool:
        revision = await self.rig.current_revision(external_id)
        stored = await self.rig.one(
            "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
            "ON r.id = a.current_revision_id WHERE a.source_id = %s AND a.external_id = %s",
            self.rig.source_id,
            external_id,
        )
        return revision[1] == "fetched" and stored == sha256(content).hexdigest()


class CycleTransport(ReplayTransport):
    """The replayed API, but for the newest commit of the default branch, which is that of the real
    remote when it is asked: ``still_gives`` asks for it (M12-100)."""

    def __init__(self, exchanges: list[Exchange], remote: Path | None, branch: str) -> None:
        super().__init__(exchanges)
        self.remote, self.branch = remote, branch

    async def send(self, hop: Hop) -> Replayed:
        value = record(REPO)
        url = f"{API}/repositories/{REPO}/commits?per_page=1"
        if hop.url.text == url and self.remote is not None:
            ref = f"refs/heads/{self.branch}^{{commit}}"
            command = [
                "/usr/bin/git",
                f"--git-dir={self.remote}",
                "rev-parse",
                "--verify",
                "-q",
                ref,
            ]
            env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.remote)}
            found = subprocess.run(command, env=env, capture_output=True, check=False)
            sha = found.stdout.decode().strip()
            entry = {
                "sha": sha,
                "url": f"{API}/repos/{value['owner']['login']}/{value['name']}/commits/{sha}",
            }
            # as GitHub: a branch without a commit is a conflict, not a listing
            said = ok(url, [entry]) if not found.returncode else answer(url, 409)
            self.exchanges.insert(0, said)
        return await super().send(hop)


def exchanges(default_branch: str = "main", remote: Path | None = None) -> CycleTransport:
    value = record(REPO, default_branch=default_branch)
    return CycleTransport(
        [
            *served(value, times=MANY),
            ok(collaborators_url(REPO), [collaborator(7)], times=MANY),
            ok(teams_url(REPO), [], times=MANY),
            ok(org_url(), org_object(), times=MANY),
            ok(tree_url(), [], times=MANY),
        ],
        remote,
        default_branch,
    )


@asynccontextmanager
async def cycle(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Cycle]:
    remote = tmp_path / f"{REPO}.git"
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / SECRET_NAME).write_text(TOKEN, encoding="utf-8")
    (secrets / SECRET_NAME).chmod(0o600)
    root = tmp_path / "mirrors"
    root.mkdir()
    transport = exchanges(remote=remote)
    ticks = Clock()

    def client(built: Source) -> GitHubClient:
        return GitHubClient(built, clock=ticks, sleep=ticks.sleep)

    spied = Spied(client_factory=client)
    spied.reported = []
    registry = Registry()
    registry.register("github", lambda: spied)
    monkeypatch.setattr(connector_api, "get", registry.get)
    monkeypatch.setattr(
        engine_source,
        "fetcher_factory",
        lambda _, source_id: replay_fetcher(transport, source_id=source_id),
    )

    def mirrors(_: Settings, source_id: UUID, __: object) -> object:
        return local_mirrors(source_id, root, {git_url(name_of(REPO)): remote})

    monkeypatch.setattr(engine_source, "mirrors_factory", mirrors)
    pool: AsyncConnectionPool[psycopg.AsyncConnection[object]] = AsyncConnectionPool(
        url, min_size=1, max_size=8, timeout=10, open=False
    )
    await pool.open(wait=True)
    try:
        settings = Settings.model_validate({"database_pool_max": 8, "secrets_dir": secrets})
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            row = await sources.upsert(
                conn,
                name="synthetic-github",
                connector_type="github",
                config=config(),
                schedule="*/5 * * * *",
                reconcile_schedule="0 3 * * *",
            )
            await secret_bindings.bind(
                conn,
                row.id,
                [SECRET_NAME],
                expected_config_digest=config_digest(row.connector_type, row.config),
                settings_named=None,
            )
        store = FakeContentStore(pool.connection)
        clock = StepClock()
        env = Env(settings, pool.connection, store, clock)
        rig = Rig(
            url,
            settings,
            pool,
            store,
            FakeBackend(),
            cast(HookedConnector, spied),  # unused by the Rig's catalog reads
            clock,
            "github",
            row.id,
            env,
        )
        yield Cycle(rig, spied, remote, transport)
    finally:
        await pool.close()
