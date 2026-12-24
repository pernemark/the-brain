"""A world for the purge (M12-6): items through the fake connector and the real sync, the real
pipeline jobs, and the command's own run on real PostgreSQL, S3 and OpenSearch.

SYNTHETIC FIXTURES. ``CANARY`` marks what a purge must take away (title, path, URL, text and link
target); external ids, which stay, hold no canary. The window and the grace are crossed by moving
the stored times back.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from brain.config import Settings
from brain.core.connector_api import FetchedItem
from brain.core.engine_env import Env
from brain.core.job_types import Clock, Job, utc_now
from brain.core.s3_content_store import S3ContentStore
from brain.operations import purge
from brain.operations.purge_run import Purge, Report
from brain.permissions import evaluator, views
from brain.permissions.hit_verification import Hit, verify_hits
from brain.relationships import traversal
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.worker import registry
from tests.core.content_store_support import (
    new_bucket_name,
    raw_client,
    write_secrets,
)
from tests.core.engine_support import make_job, make_rig
from tests.core.retired_support import FRESHNESS, HOLD_SRC, OTHER_SRC, HoldRig
from tests.core.text_support import Scripted
from tests.permissions.leak.retired_corpus import named_rig
from tests.permissions.support import scope
from tests.worker.support import database_fields

CANARY = "PURGE-CANARY"
WINDOW = timedelta(days=30)
DAY = timedelta(days=1)
DIMENSION = 32
JOBS = ("extract", "link_relationships", "infer_relationships", "index", "code_index")
# The columns that may keep an item's external id, the second one as its copy.
KEPT_COLUMNS = {("assets", "external_id"), ("assets", "path")}
_COLUMNS = (
    "SELECT c.table_name, c.column_name, c.udt_name FROM information_schema.columns c "
    "JOIN information_schema.tables t USING (table_schema, table_name) "
    "WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' "
    "AND c.udt_name IN ('text', '_text', 'varchar', 'bpchar', 'bytea', 'json', 'jsonb') "
    "ORDER BY 1, 2"
)


async def rows_of(url: str, query: str, *params: object) -> list[tuple[Any, ...]]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(query.encode(), params or None)
        return [] if cursor.description is None else await cursor.fetchall()


async def columns_holding(url: str, canary: str) -> set[tuple[str, str]]:
    """Every ``(table, column)`` with a text, ``bytea`` or JSON type that holds ``canary``. The
    tables come from the database, so one added later is covered."""
    found = set()
    columns = await rows_of(url, _COLUMNS)
    assert len(columns) > 60  # the catalog was read
    for table, column, kind in columns:
        value = (
            f"position(convert_to(%s, 'UTF8') in \"{column}\") > 0"
            if kind == "bytea"
            else f'position(%s in "{column}"::text) > 0'
        )
        if await rows_of(url, f'SELECT 1 FROM "{table}" WHERE {value} LIMIT 1', canary):
            found.add((table, column))
    return found


async def tables(url: str) -> dict[str, list[str]]:
    """Every row of every table, as text."""
    names = await rows_of(
        url,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
        "AND table_type = 'BASE TABLE' ORDER BY 1",
    )
    found = {}
    for (name,) in names:
        found[name] = [
            r[0] for r in await rows_of(url, f'SELECT t::text FROM "{name}" t ORDER BY 1')
        ]
    return found


async def expire(url: str, by: timedelta = WINDOW + DAY) -> None:
    """Everything deleted, retired or removed so far was so ``by`` ago, and every blob is past its
    grace."""
    for table, column in (
        ("assets", "deleted_at"),
        ("collections", "retired_at"),
        ("sources", "removed_at"),
    ):
        move = f"UPDATE {table} SET {column} = now() - %s WHERE {column} IS NOT NULL"
        await rows_of(url, move, by)
    await rows_of(url, "UPDATE content_objects SET stored_at = now() - interval '2 days'")


async def run_over(env: Env) -> Report:
    """One run over the stores of another world: its database, content store, mirrors and spool,
    and an alias without an index."""
    settings = env.settings.model_copy(
        update={
            "search_url": services.require(services.OPENSEARCH_URL).rstrip("/"),
            "search_index": f"t-{uuid4().hex[:16]}",
        }
    )
    env = dataclasses.replace(env, settings=settings)
    search, zoekt = OpenSearchClient(settings), ZoektClient(settings)
    try:
        async with env.connect() as conn:
            moment = await purge._moment(conn, int(WINDOW.total_seconds()), utc_now)
        return await Purge(env, search, zoekt, moment).run()
    finally:
        await search.aclose()
        await zoekt.aclose()


@dataclass
class PurgeWorld:
    hold: HoldRig
    url: str
    fields: dict[str, Any]
    handlers: dict[str, Callable[[Job], Awaitable[None]]]
    bucket: str
    env: Env
    client: Any = field(repr=False)

    # --- the sources and the pipeline ------------------------------------------------------------

    def put(
        self,
        item: str,
        text: str,
        *groups: str,
        collection: str | None = None,
        name: str | None = None,
        other: bool = False,
    ) -> None:
        """An item at a source, new or with new content. Its path ends in ``name``."""
        rig = self.hold.other if other else self.hold.rig
        path = f"docs/{name or item}.md"
        known = rig.backend.items.get(item)
        if known is not None and not known.deleted:
            rig.backend.change(item, text.encode())
            return
        principals = [g if g == "public" else rig.principal(g) for g in groups or ("g",)]
        rig.backend.add(item, path, text.encode(), principals=principals, collection=collection)

    def put_canary(self, item: str, *groups: str, collection: str | None = None) -> None:
        """An item with the canary in its path, title, URL, text and one link target."""
        text = f"# {CANARY} heading\n\nBody {CANARY} of {item}.\n\n"
        text += f"[a link](https://docs.example.org/{CANARY}/target)\n"
        self.put(item, text, *groups, collection=collection, name=f"{CANARY}-{item}")

    def source(self, *, other: bool = False) -> UUID:
        return (self.hold.other if other else self.hold.rig).source_id

    async def work(self, *kinds: str, other: bool = False) -> None:
        """The pipeline jobs of a source, or those named, in their order."""
        for kind in kinds or JOBS:
            await self.handlers[kind](self.job(kind, other=other))

    def job(self, kind: str, *, other: bool = False) -> Job:
        made = make_job(kind, self.source(other=other))
        body = {**made.payload, "run_id": str(uuid4())}
        return dataclasses.replace(made, payload=body)

    async def settle(self) -> None:
        """A sync and every job of both sources."""
        for other in (False, True):
            await (self.hold.other if other else self.hold.rig).sync()
            await self.work(other=other)

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return await rows_of(self.url, query, *params)

    async def id_of(self, item: str) -> UUID:
        ((found,),) = await self.rows("SELECT id FROM assets WHERE external_id = %s", item)
        return UUID(str(found))

    async def remove_source(self, *, other: bool = False) -> None:
        await self.rows(
            "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s",
            self.source(other=other),
        )

    # --- time ------------------------------------------------------------------------------------

    async def expire(self, by: timedelta = WINDOW + DAY) -> None:
        await expire(self.url, by)

    # --- the command -----------------------------------------------------------------------------

    @property
    def settings(self) -> Settings:
        return Settings.model_validate(self.fields)

    async def purge(self, *, dry_run: bool = False, clock: Clock = utc_now) -> Report:
        return await purge.execute(self.settings, dry_run=dry_run, clock=clock)

    async def clean(self) -> Report:
        """A run in which every step was done."""
        report = await self.purge()
        assert report.problems == []
        return report

    def environment(self) -> dict[str, str]:
        """The settings as the variables of a process."""
        return {f"BRAIN_{name.upper()}": str(value) for name, value in self.fields.items()}

    # --- what is left ----------------------------------------------------------------------------

    def objects(self) -> dict[str, bytes]:
        found: dict[str, bytes] = {}
        listed = self.client.list_objects_v2(Bucket=self.bucket).get("Contents", [])
        for item in listed:
            answer = self.client.get_object(Bucket=self.bucket, Key=item["Key"])
            found[item["Key"]] = answer["Body"].read()
        return found

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        base = str(self.fields["search_url"])
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=60) as client:
            return await client.request(method, path, json=body)

    async def indexes(self) -> list[str]:
        answer = await self.call("GET", f"/{self.fields['search_index']}-m*/_alias")
        return sorted(answer.json())

    async def documents(self) -> dict[str, dict[str, dict[str, Any]]]:
        """The documents of every index of the alias's name, whoever names it."""
        found = {}
        for index in await self.indexes():
            await self.call("POST", f"/{index}/_refresh")
            answer = await self.call("POST", f"/{index}/_search", {"size": 1000})
            hits = answer.json()["hits"]["hits"]
            found[index] = {hit["_id"]: hit["_source"] for hit in hits}
        return found

    async def documents_of(self, item: str) -> int:
        asset = str(await self.id_of(item))
        held = [d for index in (await self.documents()).values() for d in index.values()]
        return sum(document["asset_id"] == asset for document in held)

    async def everything(self) -> dict[str, Any]:
        """Every store, to compare. Not ``purge_record``: every real run replaces it, also one that
        purges nothing (M12-24, the amendment to M12-6 criterion 4). ``test_purge_metrics``
        covers it."""
        files = sorted(
            str(path)
            for name in ("git_mirror_dir", "zoekt_spool_dir")
            if name in self.fields
            for path in Path(self.fields[name]).rglob("*")
        )
        found = await tables(self.url)
        del found["purge_record"]
        return {
            "tables": found,
            "objects": self.objects(),
            "documents": await self.documents(),
            "files": files,
        }

    async def traces(self, canary: str = CANARY) -> list[str]:
        """Where ``canary`` still is: columns, objects and documents."""
        found = [f"{t}.{c}" for t, c in sorted(await columns_holding(self.url, canary))]
        found += [key for key, data in self.objects().items() if canary.encode() in data]
        for index, held in (await self.documents()).items():
            found += [f"{index}/{doc}" for doc, body in held.items() if canary in json.dumps(body)]
        return found

    # --- access ----------------------------------------------------------------------------------

    async def seen_by(self, item: str) -> list[str]:
        """Who sees the item, by every way in: ``decide``, ``visible``, ``get_asset`` (which
        ``HoldRig.seen_by`` compares), the counts, ``verify_hits`` and ``related``."""
        seen = await self.hold.seen_by(item)
        asset, source = await self.id_of(item), self.source()
        ((revision,),) = await self.rows(
            "SELECT current_revision_id FROM assets WHERE id = %s", asset
        )
        ids = [r[0] for r in await self.rows("SELECT id FROM assets WHERE source_id = %s", source)]
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            for subject in self.hold.subjects:
                within = scope(source, principals=subject)
                shown = subject.identity in seen
                hits: list[Hit[None]] = [] if revision is None else [Hit(asset, revision, None)]
                kept = await verify_hits(conn, subject, within, hits, freshness=FRESHNESS)
                assert bool(kept.hits) == (shown and revision is not None)
                related = await traversal.related(
                    conn,
                    subject,
                    within,
                    asset,
                    predicates=None,
                    depth=1,
                    limit=10,
                    freshness=FRESHNESS,
                )
                assert shown or not related.edges
                counted = await views.visible_counts(
                    conn, subject, within, source, freshness=FRESHNESS
                )
                every = await evaluator.visible(conn, subject, within, ids, freshness=FRESHNESS)
                assert sum(row.total for row in counted) == len(every)
                assert (asset in every) == shown
        return seen


@contextlib.contextmanager
def bucket_of_its_own() -> Iterator[tuple[Any, str]]:
    client = raw_client(
        services.require(services.S3_ENDPOINT),
        services.require(services.S3_ACCESS_KEY),
        services.require(services.S3_SECRET_KEY),
    )
    name = new_bucket_name()
    client.create_bucket(Bucket=name)
    try:
        yield client, name
    finally:
        for item in client.list_objects_v2(Bucket=name).get("Contents", []):
            client.delete_object(Bucket=name, Key=item["Key"])
        client.delete_bucket(Bucket=name)


def _described(item: FetchedItem) -> FetchedItem:
    """Markdown, with the path in the canonical URL."""
    return dataclasses.replace(
        item, media_type="text/markdown", canonical_url=f"https://docs.example.org/{item.path}"
    )


@contextlib.asynccontextmanager
async def purge_world(url: str, tmp: Path, **more: Any) -> AsyncIterator[PurgeWorld]:
    """Two sources with the collections ``A`` and ``B``, empty; settings of the command."""
    secrets, mirrors = tmp / "secrets", tmp / "mirrors"
    mirrors.mkdir(mode=0o700)
    write_secrets(
        secrets, services.require(services.S3_ACCESS_KEY), services.require(services.S3_SECRET_KEY)
    )
    async with contextlib.AsyncExitStack() as resources:
        client, bucket = resources.enter_context(bucket_of_its_own())
        embeddings = resources.enter_context(EmbeddingsStandIn(DIMENSION))
        fields: dict[str, Any] = {
            **database_fields(url, secrets),
            "content_store_endpoint": services.require(services.S3_ENDPOINT),
            "content_store_bucket": bucket,
            "content_store_region": "us-east-1",
            "search_url": services.require(services.OPENSEARCH_URL).rstrip("/"),
            "search_index": f"t-{uuid4().hex[:16]}",
            "search_index_replicas": 0,
            "embeddings_endpoint": embeddings.url,
            "embeddings_model": "stand-in",
            "embeddings_model_version": "1",
            "embeddings_dimension": DIMENSION,
            "git_mirror_dir": mirrors,
            "purge_retention_seconds": int(WINDOW.total_seconds()),
            **more,
        }
        base = await resources.enter_async_context(make_rig(url, connector_cls=Scripted, **fields))
        second = await resources.enter_async_context(
            make_rig(url, connector_cls=Scripted, **fields)
        )
        rigs = []
        for made, name in ((base, HOLD_SRC), (second, OTHER_SRC)):
            store = S3ContentStore(made.settings, made.pool.connection)
            env = Env(made.settings, made.pool.connection, store, made.clock)
            rigs.append(dataclasses.replace(await named_rig(made, name), env=env))
            assert isinstance(made.connector, Scripted)
            made.connector.edit_fetched = _described
            for collection in ("A", "B"):
                made.backend.collection(collection, f"Collection {collection}")
        await rows_of(url, "DELETE FROM sources WHERE name LIKE 'rig-%%'")
        connector = base.connector
        assert isinstance(connector, Scripted)
        handlers = await registry.job_handlers(rigs[0].env, resources)
        world = PurgeWorld(
            HoldRig(rigs[0], connector, rigs[1]),
            url,
            fields,
            {handler.kind: handler.handler for handler in handlers},
            bucket,
            rigs[0].env,
            client,
        )
        try:
            yield world
        finally:
            for index in await world.indexes():
                await world.call("DELETE", f"/{index}")


def clear_environment(monkeypatch: Any, world: PurgeWorld) -> None:
    """The process's settings are the world's, and nothing else."""
    for name in [name for name in os.environ if name.startswith("BRAIN_")]:
        if not name.startswith("BRAIN_TEST_"):
            monkeypatch.delenv(name)
    for name, value in world.environment().items():
        monkeypatch.setenv(name, value)
