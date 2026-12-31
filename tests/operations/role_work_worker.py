"""The work of the role ``worker`` (M12-36 criteria 3 and 4): the worker as its entry point runs it
(``composition.run``), with every job of the pipeline, its scheduler and its maintenance, on the
real services. Synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core import operator_request_loop, service_identities
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_api import FetchedItem, ItemRef, ItemTooLarge, Source
from brain.core.s3_content_store import S3ContentStore
from brain.core.secret_binding_policy import config_digest
from brain.extraction import parts_calc
from brain.operations.database_grants_policy import Role
from brain.search import reindex_job
from brain.testing import services
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.testing.fake_connector import FakeBackend
from brain.worker import composition
from tests.core.operator_request_support import ASKER, PERSON, put
from tests.core.operator_request_support import source as source_of_requests
from tests.operations.onboard_support import DeskConnector
from tests.operations.purge_support import DIMENSION, bucket_of_its_own, rows_of
from tests.operations.role_work import Place, Work, object_store
from tests.search.code_support import CodeWorld, real_world
from tests.worker.support import enqueue, restored_logging

BOUND = 120.0
SECRET = "synthetic_token"
CONFIG = {"credential_ref": SECRET}


class Working(DeskConnector):
    """Reads its credential and its known items, and gives markdown with a link of its own. The item
    ``big`` is too large while the test says so."""

    too_large = True

    async def discover(self, source: Source) -> Any:
        await source.known.lookup(["a", "b"])
        return await super().discover(source)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        if item_ref.external_id == "big" and self.too_large:
            raise ItemTooLarge
        item = await super().fetch(source, item_ref)
        link = f"https://docs.example.org/{self.connector_type}/{item_ref.external_id}"
        return dataclasses.replace(item, media_type="text/markdown", canonical_url=link)


@dataclasses.dataclass
class Running:
    """One run of the worker over sources of its own."""

    place: Place
    code: CodeWorld
    fields: dict[str, Any]
    type: str = dataclasses.field(default_factory=lambda: f"w{uuid4().hex[:8]}")

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return await rows_of(self.place.url, query, *params)

    async def source(self) -> UUID:
        """An enabled source on a schedule, whose connector may read one secret."""
        async with await psycopg.AsyncConnection.connect(self.place.url, autocommit=True) as conn:
            made = await sources.upsert(
                conn,
                name=self.type,
                connector_type=self.type,
                config=CONFIG,
                schedule="*/5 * * * *",
                reconcile_schedule="0 3 * * *",
            )
            await secret_bindings.bind(
                conn,
                made.id,
                [SECRET],
                expected_config_digest=config_digest(self.type, CONFIG),
                settings_named=None,
            )
        return made.id

    async def leftovers(self, source: UUID) -> tuple[UUID, UUID]:
        """What maintenance clears: a job past its retention and a run without a worker."""
        ((job,),) = await self.rows(
            "INSERT INTO jobs (kind, payload, idempotency_key, state, run_after, created_at, "
            "updated_at) SELECT 'extract', '{}', %s, 'succeeded', t, t, t "
            "FROM (SELECT now() - interval '60 days' AS t) old RETURNING id",
            f"old-{self.type}",
        )
        ((run,),) = await self.rows(
            "INSERT INTO sync_runs (source_id, kind, started_at, status, job_key, job_attempt) "
            "VALUES (%s, 'incremental', now() - interval '60 days', 'running', %s, 1) RETURNING id",
            source,
            f"gone-{self.type}",
        )
        return job, run

    async def trigger(self, kind: str, source: UUID) -> None:
        payload = {"source_id": str(source), "run_id": str(uuid4())}
        await enqueue(self.place.url, kind, f"{kind}-{uuid4()}", payload)

    async def idle(self, *wanted: str) -> None:
        """Until every job has succeeded and there is one of each kind that is ``wanted``."""
        async with asyncio.timeout(BOUND):
            while True:
                found = await self.rows("SELECT kind, state, last_error FROM jobs")
                bad = [row for row in found if row[1] in ("failed", "dead")]
                assert not bad, bad
                if set(wanted) <= {r[0] for r in found} and {r[1] for r in found} == {"succeeded"}:
                    return
                await asyncio.sleep(0.1)

    async def worked(self) -> None:
        backend = FakeBackend()
        reader, other = f"{self.type}:group/g", f"{self.type}:group/h"
        connector = Working(backend, self.type)
        base = f"https://docs.example.org/{self.type}"
        backend.collection("A", "Collection A")
        backend.histories["A"] = "first"  # the links are in a history (M12-106)
        backend.add("a", "a.md", f"# One\n\n[b]({base}/b)\n".encode(), principals=[reader])
        backend.add("b", "b.md", b"# Two\n\ntext\n", principals=[reader], collection="A")
        backend.add("c", "c.md", b"# Three\n\ntext\n", principals=[reader])
        # A row with a wrong size, as the bucket check leaves it for a cut object: the ``put`` of
        # ``c`` corrects it (M12-94).
        await self.rows(
            "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, 1, 'x/y') "
            "ON CONFLICT (content_hash) DO UPDATE SET size = 1 RETURNING 1",
            hashlib.sha256(b"# Three\n\ntext\n").hexdigest(),
        )
        backend.add("big", "big.md", b"# Big\n\ntext\n", principals=[reader])
        shared = f"[one]({base}/c) and [two]({base}/a)\n".encode()
        for name in ("d", "e"):  # each is a candidate of the other, with a score
            backend.add(name, f"{name}.md", b"# Same\n\n" + shared, principals=[reader])
        source = await self.source()
        old_job, old_run = await self.leftovers(source)
        code = await self.code.source()
        await self.code.repository(code, 1, {b"one.txt": b"one", b"two.txt": b"two"})
        # A revision whose blob is lost: the extract job sets it aside with a stall.
        ((lost,),) = await self.rows(
            "UPDATE asset_revisions r SET content_hash = %s FROM assets a "
            "WHERE a.current_revision_id = r.id AND a.source_id = %s "
            "AND a.path LIKE '%%two.txt' RETURNING r.id",
            f"{uuid4().hex}{uuid4().hex}",
            code,
        )
        stop = asyncio.Event()
        settings = self.place.settings(Role.WORKER, **self.fields)
        (Path(str(settings.secrets_dir)) / SECRET).write_text("synthetic-value\n")
        worker = asyncio.create_task(
            composition.run(settings, stop, connectors=((self.type, lambda: connector),))
        )
        steps = asyncio.create_task(self.steps(connector, backend, source, code, other))
        try:
            await asyncio.wait({worker, steps}, return_when=asyncio.FIRST_COMPLETED)
            assert not worker.done(), "the worker stopped early"
            await steps
        finally:
            steps.cancel()
            stop.set()
            await asyncio.wait({steps})
            await asyncio.wait_for(worker, BOUND)
        await self.left(source, code, lost)
        assert await self.rows("SELECT 1 FROM jobs WHERE id = %s", old_job) == []
        swept = await self.rows("SELECT status FROM sync_runs WHERE id = %s", old_run)
        assert swept == [("failed",)]

    async def steps(
        self, connector: Working, backend: FakeBackend, source: UUID, code: UUID, other: str
    ) -> None:
        await self.trigger("extract", code)
        await self.trigger("code_index", code)
        kinds = ("extract", "link_relationships", "infer_relationships", "index", "code_index")
        await self.idle("sync", "reconcile", *kinds)
        backend.change("a", b"# One\n\nother text\n")
        backend.set_permissions("c", [other])
        backend.delete("b")
        backend.histories["A"] = "second"
        await self.code.delete(code, 1, b"one.txt")
        connector.too_large = False
        backend.rename("big", "larger.md")  # the same revision again, now with its content
        # As after a release with another method: the same candidates are scored again.
        inferences = "UPDATE relationship_inferences SET method_version = 1"
        await self.rows(inferences)
        payload = {"source_id": str(source)}
        for kind in ("sync", "reconcile"):
            await enqueue(self.place.url, kind, f"{kind}-{uuid4()}", payload)
        await self.trigger("extract", code)
        await self.trigger("code_index", code)
        await self.idle()
        async with await psycopg.AsyncConnection.connect(self.place.url, autocommit=True) as conn:
            await reindex_job.request(conn, source)
        await self.idle("reindex")
        await self.requested(source)

    async def requested(self, source: UUID) -> None:
        """What an operator asks of the worker (M13-21): each action, and one that is refused."""
        async with await psycopg.AsyncConnection.connect(self.place.url, autocommit=True) as conn:
            for name in (ASKER, PERSON):
                await service_identities.upsert(conn, name)
            off = await source_of_requests(conn)
            await conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (off,))
            about: dict[str, Any] = {"performer": "worker", "needs_person": False}
            reindex = {"steps": [{"action": "reindex"}], "settings_digest": None, **about}
            rebuild = {"action": "rebuild_index", "lock_wait_seconds": 60, "grace_seconds": 0}
            wanted = {
                await put(conn, "queued", source_id=source, **reindex): None,
                await put(conn, "queued", source_id=off, **reindex): "source_off",
                await put(conn, "queued", steps=[rebuild], **{**about, "needs_person": True}): None,
                await put(conn, "queued", steps=[{"action": "check_index"}], **about): None,
            }
        async with asyncio.timeout(BOUND):
            found: dict[int, str | None] = {}
            while found.keys() != wanted.keys():
                await asyncio.sleep(0.1)
                ended = "SELECT number, failed_code FROM operator_requests WHERE number = ANY(%s) "
                rows = await self.rows(f"{ended} AND finished_at IS NOT NULL", list(wanted))
                found = {row[0]: row[1] for row in rows}
        assert found == wanted
        await self.idle()

    async def left(self, source: UUID, code: UUID, lost: UUID) -> None:
        """The state as it is after a run with the owner's rights."""
        items = "SELECT external_id, deleted_at IS NOT NULL FROM assets WHERE source_id = %s"
        assert set(await self.rows(items, source)) == {
            *((name, False) for name in ("a", "big", "c", "d", "e")),
            ("b", True),
        }
        scored = (
            "SELECT 1 FROM relationship_evidence e JOIN assets a ON a.id = e.evidence_asset_id "
            "WHERE a.source_id = %s AND e.score IS NOT NULL"
        )
        assert await self.rows(scored, source)
        read = (
            "SELECT r.crawl_status FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
            "WHERE a.source_id = %s AND a.external_id = 'big'"
        )
        assert await self.rows(read, source) == [("fetched",)]
        indexed = "SELECT count(*), sum(chunks) > 0 FROM search_index_entries WHERE source_id = %s"
        assert await self.rows(indexed, source) == [(5, True)]
        stalled = "SELECT attempts > 1 FROM extraction_stalls WHERE revision_id = %s"
        assert await self.rows(stalled, lost) == [(True,)]
        assert await self.rows("SELECT 1 FROM extraction_parts LIMIT 1")
        assert len(await self.rows("SELECT 1 FROM job_costs WHERE source_id = %s", source)) >= 7
        manifests = "SELECT count(*) FROM code_index_snapshots WHERE source_id = %s"
        assert await self.rows(manifests, code) == [(2,)]


@contextmanager
def requests_looked_for_often() -> Iterator[None]:
    """The loop rests for half a minute when it finds none."""
    before = operator_request_loop.EVERY_SECONDS
    operator_request_loop.EVERY_SECONDS = 0.2  # type: ignore[misc]
    try:
        yield
    finally:
        operator_request_loop.EVERY_SECONDS = before  # type: ignore[misc]


@contextmanager
def parts_for_every_result() -> Iterator[None]:
    before = parts_calc.PARTS_FROM_BYTES
    parts_calc.PARTS_FROM_BYTES = 0
    try:
        yield
    finally:
        parts_calc.PARTS_FROM_BYTES = before


@asynccontextmanager
async def worker_work(place: Place) -> AsyncIterator[Work]:
    """Sync, reconcile, extract, link, infer, index, code index and reindex, of a source that has a
    secret and of one with code; the scheduler, the maintenance and an operator's requests."""
    async with contextlib.AsyncExitStack() as stack:
        _, bucket = stack.enter_context(bucket_of_its_own())
        stack.enter_context(parts_for_every_result())  # so that the worker writes parts too
        stack.enter_context(requests_looked_for_often())
        embeddings = stack.enter_context(EmbeddingsStandIn(DIMENSION))
        stack.enter_context(restored_logging())
        directory = place.tmp / "worker"
        directory.mkdir()
        code = await stack.enter_async_context(real_world(place.url, directory))
        fields = {
            **object_store(bucket),
            "scheduler_tick_seconds": 1,
            "search_url": services.require(services.OPENSEARCH_URL).rstrip("/"),
            "search_index": f"t-{uuid4().hex[:16]}",
            "search_index_replicas": 0,
            "embeddings_endpoint": embeddings.url,
            "embeddings_model": "stand-in",
            "embeddings_model_version": "1",
            "embeddings_dimension": DIMENSION,
            "zoekt_url": code.zoekt_url,
            "zoekt_spool_dir": str(code.spool),
            "git_mirror_dir": code.mirrors,
        }
        code.store = S3ContentStore(  # type: ignore[assignment]
            place.settings(Role.WORKER, **fields), code.connect
        )

        async def work() -> None:
            await rows_of(place.url, "UPDATE sources SET enabled = false")
            await rows_of(place.url, "DELETE FROM jobs")
            await Running(place, code, fields).worked()

        yield work
