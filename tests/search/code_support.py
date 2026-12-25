"""A world for code search: its own database, real Git mirrors, and the real Zoekt with its
indexer (``BRAIN_TEST_ZOEKT_URL``, ``BRAIN_TEST_ZOEKT_SPOOL_DIR``).

Every source id is new, and Zoekt repositories are named after it, so worlds do not meet. A world
removes its repositories from Zoekt afterwards. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx

from brain.config import Settings
from brain.connectors.github import git_path_policy as github
from brain.core.catalog import assets, evidence, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.engine_env import Env
from brain.core.principals import Subject
from brain.permissions.permission_policy import Freshness
from brain.search import code_index_job
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_query_policy as query
from brain.search.code_search import CodeResults, search_code
from brain.search.zoekt_client import ZoektClient
from brain.testing import fake_git, services
from brain.testing.fake_content_store import FakeContentStore
from tests.search import query_support as q
from tests.search.support import ALICE, PLAIN, Connections, job

SPOOL_DIR = "BRAIN_TEST_ZOEKT_SPOOL_DIR"
COMMIT = "c" * 40
WAIT_SECONDS = 60


def blob_sha(content: bytes) -> str:
    return github.blob_id(content, 40)


class CodeWorld:
    def __init__(self, database_url: str, tmp_path: Path, spool: Path | None = None) -> None:
        self.connect = Connections(database_url)
        self.store = FakeContentStore(self.connect)
        self.tmp = tmp_path
        self.mirrors = tmp_path / "mirrors"
        self.mirrors.mkdir(mode=0o700)
        self.spool = spool or tmp_path / "spool"
        self.spool.mkdir(mode=0o700, exist_ok=True)
        self.zoekt_url = services.require(services.ZOEKT_URL).rstrip("/")
        self.sources: list[UUID] = []

    def settings(self, **values: Any) -> Settings:
        base: dict[str, Any] = {
            "zoekt_url": self.zoekt_url,
            "zoekt_spool_dir": str(self.spool),
            "git_mirror_dir": str(self.mirrors),
        }
        return Settings(**{**base, **values})

    def env(self, **values: Any) -> Env:
        return Env(self.settings(**values), self.connect, self.store, lambda: datetime.now(UTC))

    # --- the catalog and the mirrors ------------------------------------------------------------

    async def source(self, connector_type: str = "github", *, enabled: bool = True) -> UUID:
        async with self.connect() as conn:
            made = await sources.upsert(
                conn, name=f"s-{uuid4().hex}", connector_type=connector_type, enabled=enabled
            )
        self.sources.append(made.id)
        return made.id

    async def mirror(self, source: UUID, repo: int, files: dict[bytes, bytes | None]) -> None:
        """Commit ``files`` (None deletes) to the synthetic repository and sync its mirror."""
        path = self.tmp / f"{source}-{repo}.git"
        if path.exists():
            await fake_git.add_commits(path, [files])
        else:
            await fake_git.make_repository(path, [files])
        url = f"https://git.example.test/{source}/{repo}.git"
        store = fake_git.local_mirrors(source, self.mirrors, {url: path})
        await store.sync(f"r{repo}", url, branches=["main"])

    async def add(
        self,
        source: UUID,
        repo: int,
        path: bytes,
        content: bytes,
        *,
        kind: str = "added",
        principals: tuple[str, ...] | None = (ALICE,),
        full: str = "acme/widgets",
        collection: UUID | None = None,
    ) -> UUID:
        """The catalog's side of one file, as the GitHub connector and the engine write it."""
        revision = github.revision(blob_sha(content))
        ref = await self.store.put(content, PLAIN)
        link = github.file_link("https://git.example.test", full, COMMIT, path)
        change = Change(
            source,
            github.file_id(repo, path),
            kind,
            f"{revision}-{uuid4().hex}",
            path=github.file_path(full, path),
            title=github.file_title(path),
            canonical_url=link,
            revision=RevisionInput(revision, content_hash=ref.content_hash, media_type=PLAIN),
            collection_id=collection,
        )
        async with self.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        if principals is not None:
            await self.grant(done.asset_id, principals)
        return done.asset_id

    async def repository(
        self, source: UUID, repo: int, files: dict[bytes, bytes], **values: Any
    ) -> dict[bytes, UUID]:
        """A repository whose every file is in the mirror and the catalog."""
        await self.mirror(source, repo, dict(files))
        return {
            path: await self.add(source, repo, path, content, **values)
            for path, content in files.items()
        }

    async def delete(self, source: UUID, repo: int, path: bytes) -> None:
        external_id = github.file_id(repo, path)
        change = Change(source, external_id, "deleted", uuid4().hex, path=external_id)
        async with self.connect() as conn:
            await assets.apply_change(conn, change)

    async def grant(
        self,
        asset: UUID,
        principals: tuple[str, ...],
        status: str = "known",
        age: timedelta = timedelta(seconds=5),
    ) -> None:
        async with self.connect() as conn:
            await evidence.record(conn, asset, status, principals, datetime.now(UTC) - age)

    async def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        async with self.connect() as conn:
            return await (await conn.execute(sql.encode(), params)).fetchall()

    async def execute(self, sql: str, *params: object) -> None:
        async with self.connect() as conn:
            await conn.execute(sql.encode(), params)

    async def newest(self, source: UUID, repo: int) -> str | None:
        rows = await self.rows(
            "SELECT snapshot FROM code_index_snapshots WHERE source_id = %s AND repo_key = %s "
            "ORDER BY created_at DESC LIMIT 1",
            source,
            f"r{repo}",
        )
        return str(rows[0][0]) if rows else None

    # --- the job and the indexer ----------------------------------------------------------------

    async def run(
        self, source: UUID, transport: httpx.AsyncBaseTransport | None = None, **values: Any
    ) -> None:
        env = self.env(**values)
        client = ZoektClient(env.settings, transport)
        try:
            await code_index_job.build_handler(env, client)(job(source))
        finally:
            await client.aclose()

    def requests(self, source: UUID) -> list[str]:
        """The visible requests of the source, without the ``brain-<source>-`` prefix.

        The real indexer takes a request within seconds. On its spool, ask inside ``held_back``,
        or wait until a request has gone."""
        prefix = f"brain-{source}-"
        return sorted(
            name.removeprefix(prefix) for name in os.listdir(self.spool) if name.startswith(prefix)
        )

    @contextlib.contextmanager
    def held_back(self) -> Iterator[None]:
        """What is spooled inside goes to a directory the indexer does not look into, so
        ``requests`` sees all of it. The indexer gets it at the end, after an error too.

        First wait until no request is left: one in the real spool is not seen inside."""
        real, aside = self.spool, self.spool / f".{uuid4().hex}"
        aside.mkdir(mode=0o700)
        self.spool = aside
        try:
            yield
        finally:
            self.spool = real
            for name in os.listdir(aside):
                (aside / name).rename(real / name)
            shutil.rmtree(aside)

    async def served(self, source: UUID) -> dict[str, frozenset[str]]:
        body = {"Q": query.restriction([str(source)])}
        async with httpx.AsyncClient(base_url=self.zoekt_url, trust_env=False) as client:
            answer = (await client.post("/api/list", json=body)).raise_for_status().json()
        return {
            parsed[1]: held
            for name, held in answers.versions(answer).items()
            if (parsed := query.parse_name(name)) is not None
        }

    async def until(self, source: UUID, expected: dict[str, str]) -> None:
        """Wait until Zoekt serves exactly ``expected`` (mirror key to snapshot) of the source."""
        wanted = {key: frozenset({snapshot}) for key, snapshot in expected.items()}
        async with asyncio.timeout(WAIT_SECONDS):
            while self.requests(source) or await self.served(source) != wanted:
                await asyncio.sleep(0.2)

    async def index(self, source: UUID) -> None:
        """Run the job and wait until Zoekt serves what the manifests say."""
        await self.run(source)
        rows = await self.rows(
            "SELECT DISTINCT ON (repo_key) repo_key, snapshot FROM code_index_snapshots "
            "WHERE source_id = %s ORDER BY repo_key, created_at DESC",
            source,
        )
        await self.until(source, {str(row[0]): str(row[1]) for row in rows})

    async def remove_shards(self) -> None:
        for source in self.sources:
            for key in await self.served(source):
                (self.spool / f"brain-{source}-{key}.delete").touch()
            with contextlib.suppress(TimeoutError):
                await self.until(source, {})

    # --- the search ------------------------------------------------------------------------------

    async def find(
        self,
        text: Any,
        *source_ids: UUID,
        who: Subject | None = None,
        limit: Any = 50,
        transport: httpx.AsyncBaseTransport | None = None,
        freshness: Freshness = q.DAY,
        **values: Any,
    ) -> CodeResults:
        subject = who or q.alice()
        client = ZoektClient(self.settings(**values), transport)
        try:
            async with self.connect() as conn:
                return await search_code(
                    conn,
                    subject,
                    q.scope(subject, *source_ids),
                    text,
                    limit=limit,
                    freshness=freshness,
                    client=client,
                )
        finally:
            await client.aclose()


@contextlib.asynccontextmanager
async def real_world(database_url: str, tmp_path: Path) -> AsyncIterator[CodeWorld]:
    """A world on the spool of the real indexer."""
    found = CodeWorld(database_url, tmp_path, Path(services.require(SPOOL_DIR)))
    try:
        yield found
    finally:
        await found.remove_shards()


# --- a scripted Zoekt, in the form recorded from the pinned build --------------------------------


def chunk(text: bytes, line: int = 1, start: int = 0, *, by_name: bool = False) -> dict[str, Any]:
    place = {"ByteOffset": 100, "LineNumber": line, "Column": 1}
    hit = {"ByteOffset": 100 + start, "LineNumber": line, "Column": start + 1}
    return {
        "DebugScore": "",
        "Content": base64.b64encode(text).decode(),
        "Ranges": [{"Start": hit, "End": hit}],
        "SymbolInfo": None,
        "FileName": by_name,
        "ContentStart": place,
        "Score": 501,
        "BestLineMatch": line,
    }


def file_match(repository: str, version: str, name: str, *chunks: Any) -> dict[str, Any]:
    return {
        "FileName": name,
        "Repository": repository,
        "Version": version,
        "Language": "Text",
        "Branches": ["brain"],
        "ChunkMatches": list(chunks) or [chunk(b"needle\n")],
        "Checksum": "Kd7jYtLd0VM=",
        "Score": 5000000009.333333,
    }


def answer(*files: Any) -> dict[str, Any]:
    return {"Result": {"FileCount": 9999, "MatchCount": 9999, "Files": list(files) or None}}


def listing(repositories: dict[str, str], files: int = 2) -> dict[str, Any]:
    """A list answer: each repository at its version, its shards holding ``files`` files."""
    repos = [
        {
            "Repository": {"Name": name, "Branches": [{"Name": version, "Version": version}]},
            "Stats": {"Documents": files},
        }
        for name, version in repositories.items()
    ]
    return {"List": {"Repos": repos, "ReposMap": {}, "Crashes": 0}}


def scripted(found: dict[str, Any] | None = None, listed: dict[str, str] | None = None) -> q.Tapped:
    """A Zoekt that gives these answers, and records what it is asked. Unless told what it lists,
    it lists the repositories of the files it gives, each at the first version."""
    if listed is None:
        listed = {}
        for file in ((found or answer())["Result"]["Files"]) or []:
            if isinstance(file, dict) and isinstance(file.get("Repository"), str):
                listed.setdefault(file["Repository"], file.get("Version", ""))
    served = listing(listed)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/list":
            return httpx.Response(200, content=json.dumps(served))
        return httpx.Response(200, content=json.dumps(found or answer()))

    return q.Tapped(handle)


def searching(
    listed: dict[str, str], handler: Callable[[httpx.Request], httpx.Response]
) -> q.Tapped:
    """A Zoekt that serves ``listed``, and answers each search by ``handler``."""
    served = json.dumps(listing(listed))
    return q.Tapped(
        lambda request: (
            httpx.Response(200, content=served)
            if request.url.path == "/api/list"
            else handler(request)
        )
    )


def failing(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def repository_name(source: UUID, repo: int) -> str:
    return query.repository_name(source, f"r{repo}")
