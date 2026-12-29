"""The synthetic corpus of M11-6 in running form: fake source systems, the real connectors, the
real worker with the real jobs, and the read API on a loopback port.

The texts are ``evaluation/synthetic/corpus.toml``. Files of every format are made here. Nothing
reaches the network: GitHub, Confluence, Jira and the web site are replayed by the fakes of their
own connector tests, the file share is a temporary directory, the embeddings service is the
stand-in. Who may see what is each system's own: the file share is its owner's, and the restricted
items are a Confluence page of the group ``leads`` and a Jira issue of the security level of
``devs``.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import io
import os
import tempfile
import tomllib
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import docx
import httpx
import pptx
import psycopg
import pytest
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
from tests.connectors.github import org_git
from tests.connectors.github.kit_scenario import token_settings
from tests.connectors.github.org_engine_support import MAX_MIRROR_BYTES
from tests.connectors.github.org_fake import ALPHA, GitHubModel, OrgTransport, Thread
from tests.connectors.github.rest_support import SECRET_NAME, TOKEN
from tests.connectors.jira import model as jira_model
from tests.connectors.jira import server as jira_server
from tests.connectors.jira import site as jira_site
from tests.connectors.web.crawl_support import ROBOTS_OPEN, SiteTransport, html, status
from tests.core.content_store_support import S3Backdoor, new_bucket_name
from tests.extraction import child_adapter
from tests.mcp.support import listening
from tests.search.code_support import SPOOL_DIR, CodeWorld

CORPUS_DIR = Path(__file__).resolve().parents[2] / "evaluation" / "synthetic"
WEB = "https://docs.example.test"
FILES_BASE = "https://files.example.test/share/"
FILES_HOST = "files.example.test"
GITHUB_COLLABORATOR = "github:user/github.com/7"


def now() -> datetime:
    return datetime.now(UTC)


def corpus() -> dict[str, list[dict[str, Any]]]:
    return tomllib.loads((CORPUS_DIR / "corpus.toml").read_text(encoding="utf-8"))


# --- the files of every format ---------------------------------------------------------------


def _pdf(text: str) -> bytes:
    """A one-page PDF of ``text`` (ASCII), written by hand."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 9 Tf 40 700 Td ({escaped}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % at for at in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        table,
    )
    return bytes(out)


def _document(name: str, title: str, text: str) -> bytes:
    buffer = io.BytesIO()
    if name.endswith(".docx"):
        made = docx.Document()
        made.add_heading(title, 1)
        made.add_paragraph(text)
        made.save(buffer)
    elif name.endswith(".pptx"):
        deck = pptx.Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = text
        deck.save(buffer)
    elif name.endswith(".xlsx"):
        openpyxl: Any = importlib.import_module("openpyxl")  # untyped
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append([title])
        sheet.append([text])
        book.save(buffer)
    elif name.endswith(".pdf"):
        return _pdf(text)
    elif name.endswith(".html"):
        return (
            f"<html><head><title>{title}</title></head><body><p>{text}</p></body></html>".encode()
        )
    elif name.endswith(".md"):
        return f"# {title}\n\n{text}\n".encode()
    else:
        return f"{title}\n{text}\n".encode()
    return buffer.getvalue()


def _file_share(root: Path, items: list[dict[str, Any]]) -> None:
    for item in items:
        path = root / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_document(item["path"], item["title"], item["text"]))
        path.chmod(0o644)
    for directory in [root, *(p for p in root.rglob("*") if p.is_dir())]:
        directory.chmod(0o755)


# --- the fake systems ------------------------------------------------------------------------


def _web(items: list[dict[str, Any]]) -> SiteTransport:
    pages = {f"{WEB}/robots.txt": ROBOTS_OPEN, f"{WEB}/sitemap.xml": status(404)}
    links = [f"/{i['name']}" for i in items if i["name"] != "index"]
    for item in items:
        url = f"{WEB}/" if item["name"] == "index" else f"{WEB}/{item['name']}"
        pages[url] = html(
            *(links if item["name"] == "index" else ()),
            title=item["title"],
            body=f"<h1>{item['title']}</h1><p>{item['text']}</p>",
        )
    return SiteTransport([], pages=pages)


def _github(items: dict[str, list[dict[str, Any]]]) -> tuple[GitHubModel, dict[bytes, Any]]:
    model = GitHubModel()
    model.repos = {ALPHA: model.repos[ALPHA]}
    model.repos[ALPHA].threads = {
        i["number"]: Thread("issue", i["title"], comments=0, body=i["text"])
        for i in items["github_issue"]
    }
    files = {i["path"].encode(): i["text"].encode() for i in items["github_file"]}
    return model, files


def _confluence(items: list[dict[str, Any]]) -> confluence_model.Model:
    site = confluence_model.Model(
        configured=("ALPHA",),
        spaces=["ALPHA"],
        groups={"staff": ["u-bob"], "leads": ["u-cat"], "devs": ["u-ann"]},
    )
    for item in items:
        site.add(item["id"], "ALPHA", title=item["title"])
        site.bodies[item["id"]] = f"<p>{item['text']}</p>"
        if item.get("restricted"):
            site.restrict(item["id"], groups=["leads"])
    return site


def _jira(items: list[dict[str, Any]]) -> jira_model.Model:
    site = jira_model.Model(
        configured=("ALPHA",),
        stamp=now,
        members={"staff": ["u-bob"], "devs": ["u-ann"]},
        level_groups=["devs"],
        active={"u-ann": True, "u-bob": True},
    )
    site.projects = {"10000": jira_model.Space("ALPHA", ["staff"], [], ["devs"])}
    for item in items:
        level = jira_model.LEVEL if item.get("restricted") else None
        site.add(
            item["id"],
            "10000",
            item["key"],
            summary=item["title"],
            description=item["text"],
            level=level,
        )
    return site


async def _drop_indexes(settings: Settings) -> None:
    alias = settings.search_index
    async with httpx.AsyncClient(base_url=str(settings.search_url), trust_env=False) as client:
        found = await client.get(f"/_cat/indices/{alias}*", params={"format": "json"})
        for entry in found.json() if found.status_code == 200 else []:
            await client.delete(f"/{entry['index']}")


# --- the world -------------------------------------------------------------------------------


@dataclass
class World:
    """The platform over the corpus: ``url`` of its database, ``address`` of its read API, and a
    token for each of the two callers."""

    url: str
    address: str
    tokens: dict[str, str] = field(default_factory=dict)


@contextlib.contextmanager
def _bucket() -> Iterator[tuple[str, str]]:
    endpoint = services.require(services.S3_ENDPOINT)
    name = new_bucket_name()
    backdoor = S3Backdoor(endpoint, name)
    backdoor.create_bucket()
    try:
        yield endpoint, name
    finally:
        with contextlib.suppress(Exception):
            backdoor.drop_bucket()


def _secrets(directory: Path, url: str) -> None:
    directory.mkdir()
    values = {
        "database_password": str(conninfo_to_dict(url)["password"]),
        "content_store_access_key": os.environ["BRAIN_TEST_S3_ACCESS_KEY"],
        "content_store_secret_key": os.environ["BRAIN_TEST_S3_SECRET_KEY"],
        SECRET_NAME: TOKEN,
        "confluence_token": confluence_server.TOKEN,
        "jira_token": jira_server.TOKEN,
    }
    for name, value in values.items():
        (directory / name).write_text(value, encoding="utf-8")


def _principals(root: Path) -> dict[str, list[str]]:
    """``planner`` is in every group and owns the file share; ``intern`` is staff and a second
    collaborator of the repository."""
    wiki, tracker = (
        confluence_server.INSTANCE,
        jira_server.INSTANCE,
    )
    intern = [
        f"confluence:group/{wiki}/staff",
        f"jira:group/{tracker}/staff",
        "github:user/github.com/8",
    ]
    planner = [
        *intern,
        f"confluence:group/{wiki}/leads",
        f"jira:group/{tracker}/devs",
        f"fs:uid/{FILES_HOST}/{root.stat().st_uid}",
        GITHUB_COLLABORATOR,
    ]
    return {"intern": intern, "planner": planner}


async def _finished(url: str, count: int) -> None:
    """Wait until every job has succeeded and nothing new comes."""
    async with asyncio.timeout(90):
        while True:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                found = await (await conn.execute("SELECT kind, state FROM jobs")).fetchall()
            assert not [r for r in found if r[1] in ("failed", "dead")], found
            if len(found) >= count and all(row[1] == "succeeded" for row in found):
                return
            await asyncio.sleep(0.05)


async def _ingest(env: Env, url: str, ids: list[UUID]) -> None:
    stop = asyncio.Event()
    async with contextlib.AsyncExitStack() as resources:
        with child_adapter.child_in_place_of_the_service():
            handlers = await registry.job_handlers(env, resources)
        worker = asyncio.create_task(
            engine.run_worker(env, stop, extra=handlers, poll_seconds=0.02, lease_seconds=3600)
        )
        try:
            for kind in ("sync",):
                async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                    for source in ids:
                        payload = {"source_id": str(source)}
                        await jobs.enqueue(
                            conn, kind, payload, f"{kind}:{source}", max_attempts=1, clock=now
                        )
                    done = await (await conn.execute("SELECT count(*) FROM jobs")).fetchone()
                assert done is not None
                await _finished(url, int(done[0]))
                assert not worker.done()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 60)


@asynccontextmanager
async def synthetic_world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    items = corpus()
    with (
        temporary_database(services.database_url()) as url,
        tempfile.TemporaryDirectory(prefix="synthetic-") as name,
        _bucket() as (endpoint, bucket),
        EmbeddingsStandIn() as embeddings,
    ):
        tmp = Path(name)
        root, mirrors, remotes, secrets = (tmp / n for n in ("share", "mirrors", "git", "secrets"))
        for directory in (root, mirrors, remotes):
            directory.mkdir(mode=0o700)
        _secrets(secrets, url)
        _file_share(root, items["files"])
        github, repository = _github(items)
        heads = await org_git.build(github, remotes, {"alpha": repository})
        wiki = _confluence(items["confluence"])
        tracker = _jira(items["jira"])

        spool = services.require(SPOOL_DIR)
        fields: dict[str, Any] = {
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
        }
        parts = conninfo_to_dict(url)
        fields |= {
            "database_host": str(parts["host"]),
            "database_port": int(str(parts["port"])),
            "database_name": str(parts["dbname"]),
            "database_user": str(parts["user"]),
        }
        office = {"office_extractor_endpoint": child_adapter.ENDPOINT}
        settings = Settings.model_validate(fields | office | WIDE_LIMITS)

        transports: dict[str, ReplayTransport] = {
            "web": _web(items["web"]),
            "github": OrgTransport(github),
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
                source_id, mirrors, heads.urls, git_max_mirror_bytes=given.git_max_mirror_bytes
            )

        known = Registry()
        known.register("web", WebConnector)
        known.register("files", files_connector.factory)
        known.register("github", github_connector.factory)
        known.register(
            "confluence",
            lambda: ConfluenceConnector(
                confluence_model.SiteReads(now), now, confluence_model.never_sleep
            ),
        )
        known.register("jira", lambda: JiraConnector(jira_site.SiteReads(tracker, now), now))
        monkeypatch.setattr(connector_api, "get", known.get)
        monkeypatch.setattr(engine_source, "fetcher_factory", fetcher)
        monkeypatch.setattr(engine_source, "mirrors_factory", mirrors_of)

        configs: dict[str, tuple[dict[str, Any], str | None]] = {
            "web": (
                {
                    "seeds": [{"url": f"{WEB}/"}],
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
            "github": (token_settings(), SECRET_NAME),
            "confluence": (confluence_server.config("ALPHA"), "confluence_token"),
            "jira": (jira_server.config("ALPHA"), "jira_token"),
        }
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            for kind, (config, secret) in configs.items():
                made = await sources.upsert(
                    conn, name=f"synthetic-{kind}", connector_type=kind, config=config
                )
                types[made.id] = kind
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
                settings, database.connection, S3ContentStore(settings, database.connection), now
            )
            await _ingest(env, url, list(types))
            authenticator = FakeAuthenticator()
            app = create_app(
                settings,
                {},
                authenticator=authenticator,
                mapping_provider=FakeMappingProvider(direct=_principals(root)),
            )
            async with app.router.lifespan_context(app), listening(app) as address:
                world = World(url, address)
                for caller in ("planner", "intern"):
                    world.tokens[caller] = authenticator.issue("user", caller, timedelta(hours=1))
                yield world
        finally:
            await database.close()
            await _drop_indexes(settings)
            code = CodeWorld(url, tmp / "cleanup", Path(spool))
            code.sources = [source for source, kind in types.items() if kind == "github"]
            await code.remove_shards()
