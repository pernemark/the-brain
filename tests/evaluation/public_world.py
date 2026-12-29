"""The platform over the public corpus: the five real connectors against the fakes of
``public_fakes``, the real worker and jobs, and the read API on a loopback port (M11-2)."""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI
from psycopg.conninfo import conninfo_to_dict

from brain.api.app import create_app
from brain.config import Settings
from brain.connectors.confluence.connector import ConfluenceConnector
from brain.connectors.files import connector as files_connector
from brain.connectors.github import connector as github_connector
from brain.connectors.jira.connector import JiraConnector
from brain.connectors.web.connector import WebConnector
from brain.core import connector_api, db, engine, engine_source, jobs
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_registry import Registry
from brain.core.engine_env import Env
from brain.core.s3_content_store import S3ContentStore
from brain.core.secret_binding_policy import config_digest
from brain.testing import services
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.testing.fake_fetch import FAKE_PUBLIC_ADDRESS, ReplayTransport, replay_fetcher
from brain.testing.fake_git import local_mirrors
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from brain.testing.postgres import temporary_database
from brain.worker import registry
from tests.api.read_support import WIDE_LIMITS
from tests.connectors.confluence import model as confluence_model
from tests.connectors.confluence import server as confluence_server
from tests.connectors.github.org_engine_support import MAX_MIRROR_BYTES
from tests.connectors.github.org_fake import OrgTransport
from tests.connectors.github.rest_support import SECRET_NAME
from tests.connectors.github.sync_support import config as github_config
from tests.connectors.jira import model as jira_model
from tests.connectors.jira import server as jira_server
from tests.connectors.jira import site as jira_site
from tests.connectors.web.crawl_support import SiteTransport
from tests.evaluation import public_fakes, synthetic_world
from tests.extraction import child_adapter
from tests.mcp.support import listening
from tests.search.code_support import SPOOL_DIR, CodeWorld

FILES_BASE = synthetic_world.FILES_BASE
FILES_HOST = synthetic_world.FILES_HOST
PASS_SECONDS = 150


@dataclass
class World:
    url: str
    address: str
    env: Env
    ids: dict[str, UUID]  # connector type -> source
    git: public_fakes.Git
    settings: Settings
    app: FastAPI
    authenticator: FakeAuthenticator
    # The source systems, for a test that changes them after the corpus is synced (M11-4).
    share: Path
    wiki: confluence_model.Model
    tracker: jira_model.Model
    web: SiteTransport
    tokens: dict[str, str] = field(default_factory=dict)

    async def sync(self, *kinds: str, job: str = "sync") -> None:
        """One pass of each source (a ``sync`` or a ``reconcile``), and every job that follows."""
        stop = asyncio.Event()
        async with contextlib.AsyncExitStack() as resources:
            with child_adapter.child_in_place_of_the_service():
                handlers = await registry.job_handlers(self.env, resources)
            worker = asyncio.create_task(
                engine.run_worker(
                    self.env, stop, extra=handlers, poll_seconds=0.02, lease_seconds=3600
                )
            )
            try:
                async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
                    for kind in kinds:
                        source = self.ids[kind]
                        payload = {"source_id": str(source)}
                        await jobs.enqueue(
                            conn,
                            job,
                            payload,
                            f"{job}:{source}:{uuid4().hex}",  # one job for each pass
                            max_attempts=1,
                            clock=synthetic_world.now,
                        )
                    await self._finished(conn)
                    assert not worker.done()
            finally:
                stop.set()
                await asyncio.wait_for(worker, 60)

    async def _finished(self, conn: psycopg.AsyncConnection[Any]) -> None:
        query = (
            "SELECT count(*) FILTER (WHERE state IN ('failed', 'dead')),"
            " count(*) FILTER (WHERE state <> 'succeeded') FROM jobs"
        )
        async with asyncio.timeout(PASS_SECONDS):
            while True:
                row = await (await conn.execute(query)).fetchone()
                assert row is not None
                bad, open_ = row
                if bad:
                    found = await conn.execute(
                        "SELECT kind, state, last_error FROM jobs"
                        " WHERE state IN ('failed', 'dead') LIMIT 5"
                    )
                    raise AssertionError(await found.fetchall())
                if not open_:
                    return
                await asyncio.sleep(0.2)


@asynccontextmanager
async def public_world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    """The world with the sources added and nothing synced yet; ``main`` of maven-resolver is at
    the commit that still holds the file a later commit removes."""
    with (
        temporary_database(services.database_url()) as url,
        tempfile.TemporaryDirectory(prefix="public-") as name,
        synthetic_world._bucket() as (endpoint, bucket),
        EmbeddingsStandIn() as embeddings,
    ):
        tmp = Path(name)
        root, mirrors, remotes, secrets = (tmp / n for n in ("share", "mirrors", "git", "secrets"))
        for directory in (root, mirrors, remotes):
            directory.mkdir(mode=0o700)
        synthetic_world._secrets(secrets, url)
        public_fakes.file_share(root)
        git = await public_fakes.github(remotes)
        wiki = public_fakes.confluence()
        tracker = public_fakes.jira()

        spool = services.require(SPOOL_DIR)
        parts = conninfo_to_dict(url)
        settings = Settings.model_validate(
            {
                "secrets_dir": secrets,
                "local_roots": [str(root)],
                "git_mirror_dir": str(mirrors),
                "git_max_mirror_bytes": MAX_MIRROR_BYTES,
                "zoekt_url": services.require(services.ZOEKT_URL),
                "zoekt_spool_dir": spool,
                "tika_endpoint": services.require(services.TIKA_URL),
                "search_url": services.require(services.OPENSEARCH_URL),
                "search_index": f"t-{uuid4().hex[:16]}",
                "content_store_endpoint": endpoint,
                "content_store_bucket": bucket,
                "content_store_region": "us-east-1",
                "embeddings_endpoint": embeddings.url,
                "embeddings_model": "stand-in",
                "embeddings_model_version": "1",
                "embeddings_dimension": 64,
                "database_pool_max": 8,
                "database_host": str(parts["host"]),
                "database_port": int(str(parts["port"])),
                "database_name": str(parts["dbname"]),
                "database_user": str(parts["user"]),
                "office_extractor_endpoint": child_adapter.ENDPOINT,
            }
            | WIDE_LIMITS
        )

        site = public_fakes.web()
        transports: dict[str, ReplayTransport] = {
            "web": site,
            "github": OrgTransport(git.model),
            "confluence": confluence_model.live(wiki),
            "jira": jira_site.live(tracker),
        }
        hosts = {
            "web": "docs.example.test",
            "github": "api.github.com",
            "confluence": "wiki.example.test",
            "jira": "jira.example.test",
        }
        types: dict[UUID, str] = {}

        def fetcher(_: Settings, source_id: UUID) -> Any:
            kind = types[source_id]
            if kind not in transports:  # the file share fetches nothing over HTTP
                return replay_fetcher([], source_id=source_id)
            answers = {hosts[kind]: (FAKE_PUBLIC_ADDRESS,)}
            return replay_fetcher(transports[kind], source_id=source_id, answers=answers)

        def mirrors_of(given: Settings, source_id: UUID, _: Any) -> Any:
            return local_mirrors(
                source_id,
                mirrors,
                git.remotes.urls,
                git_max_mirror_bytes=given.git_max_mirror_bytes,
            )

        known = Registry()
        known.register("web", WebConnector)
        known.register("files", files_connector.factory)
        known.register("github", github_connector.factory)
        known.register(
            "confluence",
            lambda: ConfluenceConnector(
                confluence_model.SiteReads(synthetic_world.now),
                synthetic_world.now,
                confluence_model.never_sleep,
            ),
        )
        known.register(
            "jira",
            lambda: JiraConnector(
                jira_site.SiteReads(tracker, synthetic_world.now), synthetic_world.now
            ),
        )
        monkeypatch.setattr(connector_api, "get", known.get)
        monkeypatch.setattr(engine_source, "fetcher_factory", fetcher)
        monkeypatch.setattr(engine_source, "mirrors_factory", mirrors_of)

        configs: dict[str, tuple[dict[str, Any], str | None]] = {
            "web": (
                {
                    "seeds": [{"url": f"{public_fakes.WEB}/"}],
                    "include": [{"scheme": "https", "host": "docs.example.test"}],
                    "min_delay_seconds": 0,
                },
                None,
            ),
            "files": (
                {
                    "backend": "local",
                    "root": str(root),
                    "base_url": FILES_BASE,
                    "principal_host": FILES_HOST,
                },
                None,
            ),
            "github": (
                github_config(orgs=((public_fakes.ORG, public_fakes.ORG_ID),)),
                SECRET_NAME,
            ),
            "confluence": (confluence_server.config("MAVEN"), "confluence_token"),
            "jira": (jira_server.config("MRESOLVER"), "jira_token"),
        }
        ids: dict[str, UUID] = {}
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            for kind, (config, secret) in configs.items():
                made = await sources.upsert(
                    conn, name=f"public-{kind}", connector_type=kind, config=config
                )
                types[made.id], ids[kind] = kind, made.id
                if secret is not None:
                    await secret_bindings.bind(
                        conn,
                        made.id,
                        [secret],
                        expected_config_digest=config_digest(made.connector_type, made.config),
                        settings_named=None,
                    )

        database = db.Database(settings)
        await database.open()
        (tmp / "cleanup").mkdir()
        try:
            env = Env(
                settings,
                database.connection,
                S3ContentStore(settings, database.connection),
                synthetic_world.now,
            )
            authenticator = FakeAuthenticator()
            app = create_app(
                settings,
                {},
                authenticator=authenticator,
                mapping_provider=FakeMappingProvider(direct=synthetic_world._principals(root)),
            )
            async with app.router.lifespan_context(app), listening(app) as address:
                world = World(
                    url,
                    address,
                    env,
                    ids,
                    git,
                    settings,
                    app,
                    authenticator,
                    root,
                    wiki,
                    tracker,
                    site,
                )
                for caller in ("planner", "intern"):
                    world.tokens[caller] = authenticator.issue("user", caller, timedelta(hours=1))
                yield world
        finally:
            await database.close()
            await synthetic_world._drop_indexes(settings)
            code = CodeWorld(url, tmp / "cleanup", Path(spool))
            code.sources = [source for source, kind in types.items() if kind == "github"]
            await code.remove_shards()
