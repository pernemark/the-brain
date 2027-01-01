"""A removal waits for the jobs that can still write what they made of a removed revision
(M12-130), on real PostgreSQL, S3 and OpenSearch, with the real worker where a job runs. Synthetic
data only."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import jobs, worker
from brain.core.job_types import Job
from brain.extraction import extract_job, extraction_stalls, extraction_store
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.operations import revisions, revisions_run
from brain.relationships import embedding_inference, infer_job, link_calc, store
from brain.relationships.claims import RevisionRef
from brain.search import code_index_job, code_manifest, index_job, reindex_job
from tests.operations.purge_support import PurgeWorld, purge_world
from tests.operations.revisions_support import BETA, ITEM, History, history, sha
from tests.operations.runner_support import report
from tests.operations.test_revisions import reads_of
from tests.operations.test_revisions_requests import site_of

pytestmark = pytest.mark.anyio

LATE = "LATE-DELTA-TEXT"
DELTA = f"# Heading {LATE}\n\nThe {LATE} body.\n"
EPSILON = "# Heading\n\nThe epsilon text, which replaces it.\n"

Handler = Callable[[Job], Awaitable[None]]


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


class Gate:
    """Holds the one who passes until it is opened."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.opened = asyncio.Event()

    async def hold(self) -> None:
        self.entered.set()
        await self.opened.wait()


class Waiting(MarkdownExtractor):
    """The Markdown adapter, which waits with the bytes that carry the marker."""

    def __init__(self, gate: Gate, *, unavailable: bool = False) -> None:
        self.gate = gate
        self.unavailable = unavailable

    async def extract(self, request: ExtractionRequest) -> Any:
        if LATE.encode() in request.content:
            await self.gate.hold()
            if self.unavailable:
                raise ExtractorUnavailable
        return await super().extract(request)


def extracting(world: PurgeWorld, adapter: MarkdownExtractor) -> Handler:
    return extract_job.build_handler(world.env, Extractors([adapter]))


@contextlib.asynccontextmanager
async def working(world: PurgeWorld, kind: str, handler: Handler) -> AsyncIterator[Any]:
    """A worker with one job of ``kind`` queued; cancelled on the way out unless it has ended."""
    async with world.env.connect() as conn:
        await jobs.enqueue(conn, kind, world.job(kind).payload, f"{kind}:{uuid4()}", max_attempts=1)
    stop = asyncio.Event()
    task = asyncio.create_task(
        worker.run(world.env.connect, {kind: handler}, stop, kinds=[kind], poll_seconds=0.05)
    )
    try:
        yield task
        stop.set()
        if not task.cancelling():
            async with asyncio.timeout(60):
                await task
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def states(world: PurgeWorld) -> list[str]:
    return [state for (state,) in await world.rows("SELECT state FROM jobs ORDER BY created_at")]


async def ended(world: PurgeWorld, state: str) -> None:
    async with asyncio.timeout(60):
        while await states(world) != [state]:
            await asyncio.sleep(0.05)


async def delta(made: History) -> None:
    """``DELTA`` becomes current, fetched and not yet extracted."""
    made.world.put(ITEM, DELTA)
    await made.world.hold.rig.sync()
    ((found,),) = await made.world.rows(
        "SELECT current_revision_id FROM assets WHERE id = %s", made.asset
    )
    made.ids["delta"] = UUID(str(found))
    await made.world.rows("DELETE FROM jobs")


async def replaced(made: History) -> None:
    """``DELTA`` is an earlier revision now, and its bytes are old enough."""
    made.world.put(ITEM, EPSILON)
    await made.world.hold.rig.sync()
    await made.world.expire()
    await made.world.rows("DELETE FROM jobs WHERE state <> 'running'")


async def nothing_left(made: History) -> None:
    for query in (
        "SELECT count(*) FROM extractions WHERE content_hash = %s",
        "SELECT count(*) FROM content_objects WHERE content_hash = %s",
        "SELECT count(*) FROM asset_revisions WHERE content_hash = %s",
    ):
        assert await made.world.rows(query, sha(DELTA)) == [(0,)], query
    assert not any(LATE.encode() in data for data in made.world.objects().values())
    assert (await made.row("delta"))[:2] == ("removed", None)


def told(done: revisions_run.Removal) -> tuple[int, int, str | None]:
    return len(done.removed), len(done.unfinished), done.waits_for


# --- 1 and 2: the job that took the revision ----------------------------------------------------


async def test_the_removal_waits_for_the_extract_job_that_took_the_revision(
    world: PurgeWorld,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    made = await history(world)
    await delta(made)
    gate = Gate()
    async with working(world, "extract", extracting(world, Waiting(gate))):
        async with asyncio.timeout(60):
            await gate.entered.wait()
        await replaced(made)
        assert told(await made.remove("delta")) == (0, 1, "extract")
        listed = (await made.count()).report()["revisions"]
        states_shown = {each["id"]: each["state"] for each in listed}
        assert states_shown[str(made.ids["delta"])] == "removing"

        # The command: exit 1, and the sentence.
        for name, value in world.environment().items():
            monkeypatch.setenv(name, value)
        argv = ["remove", "--source", "hold-src", "--item", ITEM]
        argv += ["--revision", str(made.ids["delta"]), "--expected", "0" * 64]
        capsys.readouterr()
        assert await asyncio.to_thread(revisions.main, argv) == revisions.LEFT
        assert revisions.WAITS_FOR.format("extract") in capsys.readouterr().out

        # Over MCP: incomplete, with the same report.
        site = await site_of(world, tmp_path)
        asked = {
            "action": "remove_revisions",
            "source": str(world.source()),
            "item": ITEM,
            "revisions": [str(made.ids["delta"])],
            "expected_digest": await made.digest(),
        }
        (left,) = await site.carried(await site.ask(asked))
        assert left.failed_code == "incomplete", left.result
        assert report(left)[2]["waits_for"] == "extract"
        assert report(left)[2]["unfinished"] == [str(made.ids["delta"])]
        await world.rows("DELETE FROM jobs WHERE kind <> 'extract'")

        ((name,),) = await world.rows(
            "SELECT source_revision FROM asset_revisions WHERE id = %s", made.ids["delta"]
        )
        answers = await reads_of(world, tmp_path, made, [name])
        assert not any(LATE in text for _, text in answers)
        assert await made.held(DELTA)
        gate.opened.set()
        await ended(world, "succeeded")

    # What the job put is found by its record, and is young: the usual wait, then nothing is left.
    ((records,),) = await world.rows(
        "SELECT count(*) FROM extractions WHERE content_hash = %s", sha(DELTA)
    )
    assert records == 1
    young = await made.remove("delta", expected="0" * 64)
    assert told(young) == (0, 1, None)
    assert young.waits_until is not None
    await world.expire()
    assert told(await made.remove("delta", expected="0" * 64)) == (1, 0, None)
    await nothing_left(made)


# --- 3: the job ends without a result, is stopped, or its worker is killed -----------------------


async def test_a_job_that_ends_with_nothing_stored(world: PurgeWorld) -> None:
    made = await history(world)
    await delta(made)
    gate = Gate()
    handler = extracting(world, Waiting(gate, unavailable=True))
    async with working(world, "extract", handler):
        async with asyncio.timeout(60):
            await gate.entered.wait()
        await replaced(made)
        assert told(await made.remove("delta")) == (0, 1, "extract")
        gate.opened.set()
        await ended(world, "succeeded")
    assert told(await made.remove("delta", expected="0" * 64)) == (1, 0, None)
    await nothing_left(made)


async def test_a_stopped_job_is_waited_for_until_a_worker_has_ended_it(world: PurgeWorld) -> None:
    made = await history(world)
    await delta(made)
    gate = Gate()
    async with working(world, "extract", extracting(world, Waiting(gate))) as task:
        async with asyncio.timeout(60):
            await gate.entered.wait()
        await replaced(made)
        task.cancel()  # as a worker that is killed: the job stays ``running``
    assert await states(world) == ["running"]
    await world.rows("UPDATE jobs SET lease_until = now() - interval '1 hour', max_attempts = 2")
    # Whatever the lease says.
    assert told(await made.remove("delta")) == (0, 1, "extract")

    stop = asyncio.Event()
    handlers = {"extract": world.handlers["extract"]}
    task = asyncio.create_task(worker.run(world.env.connect, handlers, stop, poll_seconds=0.05))
    await ended(world, "succeeded")
    stop.set()
    await task
    assert told(await made.remove("delta", expected="0" * 64)) == (1, 0, None)
    await nothing_left(made)


# --- 4: which jobs make it wait ------------------------------------------------------------------


async def job_row(world: PurgeWorld, kind: str, *, other: bool = False, lease: bool = True) -> Job:
    async with world.env.connect() as conn:
        payload = world.job(kind, other=other).payload
        await jobs.enqueue(conn, kind, payload, f"{kind}:{uuid4()}", max_attempts=1)
        if not lease:
            return world.job(kind, other=other)
        found = await jobs.lease(conn, "test", [kind], 60.0)
    assert found is not None
    return found


@pytest.mark.parametrize(
    "kind",
    [
        extract_job.JOB_KIND,
        infer_job.JOB_KIND,
        code_index_job.JOB_KIND,
        index_job.JOB_KIND,
        reindex_job.JOB_KIND,
    ],
)
async def test_a_running_job_that_can_write_late(world: PurgeWorld, kind: str) -> None:
    made = await history(world)
    await world.rows("DELETE FROM jobs")
    job = await job_row(world, kind)
    assert told(await made.remove("beta", "retag")) == (0, 2, kind)
    assert await made.held(BETA)
    async with world.env.connect() as conn:
        await jobs.complete(conn, job)
    assert told(await made.remove("beta", "retag", expected="0" * 64)) == (2, 0, None)
    assert not await made.held(BETA)


@pytest.mark.parametrize("left", ["queued", "failed", "dead", "sync", "link_relationships", "else"])
async def test_what_does_not_make_it_wait(world: PurgeWorld, left: str) -> None:
    made = await history(world)
    await world.rows("DELETE FROM jobs")
    if left == "queued":
        await job_row(world, "extract", lease=False)
    elif left == "else":  # a job of a source that has nothing with these bytes
        await job_row(world, "extract", other=True)
    elif left in ("failed", "dead"):
        await job_row(world, "extract")
        await world.rows("UPDATE jobs SET state = %s, lease_owner = NULL, lease_until = NULL", left)
    else:
        await job_row(world, left)
    assert told(await made.remove("beta", "retag")) == (2, 0, None)
    assert not await made.held(BETA)


async def test_the_same_bytes_in_another_source(world: PurgeWorld) -> None:
    made = await history(world)
    world.put("elsewhere", BETA, other=True)
    await world.hold.other.sync()
    await world.work(other=True)
    await world.expire()
    await world.rows("DELETE FROM jobs")
    job = await job_row(world, "extract", other=True)
    assert told(await made.remove("beta", "retag")) == (0, 2, "extract")
    async with world.env.connect() as conn:
        await jobs.complete(conn, job)
    assert told(await made.remove("beta", "retag", expected="0" * 64)) == (2, 0, None)
    assert await made.held(BETA)  # the other source's


async def test_a_job_that_begins_while_step_one_is_not_committed(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)
    await world.rows("DELETE FROM jobs")
    real = code_manifest.forget_revisions
    begun: list[Job] = []

    async def and_a_job(conn: Any, ids: Any) -> None:
        await real(conn, ids)
        if not begun:  # the last statement of step 1, which still holds the revisions
            begun.append(await job_row(world, "extract"))

    monkeypatch.setattr(code_manifest, "forget_revisions", and_a_job)
    assert told(await made.remove("beta", "retag")) == (0, 2, "extract")


# --- 5: what each of the other jobs can still write ----------------------------------------------


async def test_the_writes_that_are_refused_for_a_removed_revision(world: PurgeWorld) -> None:
    made = await history(world)
    beta = made.ids["beta"]
    await made.remove("beta")
    pending = extraction_store.Pending(beta, made.asset, sha(BETA), "text/markdown", None)
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        await extraction_store.write_link(
            conn, pending, selection="late", outcome="no_extractor", extraction_id=None
        )
        stalled = await extraction_stalls.record(
            conn,
            asset_id=made.asset,
            revision_id=beta,
            selection="late",
            reason="blob_missing",
            extractor=None,
        )
        assert stalled is None
        for methods in (link_calc.LINK_METHODS, infer_job.METHODS):  # and so no parse record
            done = await store.record(conn, RevisionRef(made.asset, beta), methods, [])
            assert done.status == "stale"
    for table in ("revision_extractions", "extraction_stalls"):
        query = f"SELECT count(*) FROM {table} WHERE revision_id = %s"
        assert await world.rows(query, beta) == [(0,)]


async def test_a_vector_that_the_infer_job_writes_late(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)
    await delta(made)
    await world.work("extract", "link_relationships")
    gate = Gate()
    real = embedding_inference.embed  # type: ignore[attr-defined]

    async def held(embedder: Any, texts: Any, task: Any, **more: Any) -> Any:
        if LATE in str(texts):
            await gate.hold()
        return await real(embedder, texts, task, **more)

    monkeypatch.setattr(embedding_inference, "embed", held)
    vectors = "SELECT count(*) FROM relationship_vectors WHERE revision_id = %s"
    async with working(world, infer_job.JOB_KIND, world.handlers[infer_job.JOB_KIND]):
        async with asyncio.timeout(60):
            await gate.entered.wait()
        await replaced(made)
        assert told(await made.remove("delta")) == (0, 1, infer_job.JOB_KIND)
        gate.opened.set()
        await ended(world, "succeeded")
    assert await world.rows(vectors, made.ids["delta"]) == [(1,)]
    await world.expire()
    assert told(await made.remove("delta", expected="0" * 64)) == (1, 0, None)
    assert await world.rows(vectors, made.ids["delta"]) == [(0,)]
    await nothing_left(made)


async def test_a_document_that_the_index_job_writes_late(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await history(world)
    await delta(made)
    await world.work("extract")
    gate = Gate()
    real = index_job.asset_content  # type: ignore[attr-defined]

    async def held(env: Any, conn: Any, embedder: Any, space: Any, pending: Any) -> Any:
        content = await real(env, conn, embedder, space, pending)
        if pending.revision_id == made.ids["delta"]:
            await gate.hold()
        return content

    monkeypatch.setattr(index_job, "asset_content", held)

    async def indexed() -> bool:
        found = await world.documents()
        return LATE in json.dumps([list(index.values()) for index in found.values()])

    async with working(world, index_job.JOB_KIND, world.handlers[index_job.JOB_KIND]):
        async with asyncio.timeout(60):
            await gate.entered.wait()
        await replaced(made)
        assert told(await made.remove("delta")) == (0, 1, index_job.JOB_KIND)
        gate.opened.set()
        await ended(world, "succeeded")
    assert await indexed()
    # No job runs, and the document still stands.
    assert told(await made.remove("delta", expected="0" * 64)) == (0, 1, index_job.JOB_KIND)
    await world.work("extract", "index")
    await world.expire()
    assert told(await made.remove("delta", expected="0" * 64)) == (1, 0, None)
    assert not await indexed()
    await nothing_left(made)


async def test_manifest_rows_that_a_code_index_job_writes_late(world: PurgeWorld) -> None:
    made = await history(world)
    await world.rows("DELETE FROM jobs")
    job = await job_row(world, code_index_job.JOB_KIND)
    assert told(await made.remove("beta", "retag")) == (0, 2, code_index_job.JOB_KIND)
    key = (world.source(), "r1", "a" * 64)
    await world.rows(
        "INSERT INTO code_index_snapshots (source_id, repo_key, snapshot, created_at, files) "
        "VALUES (%s, %s, %s, now(), 1)",
        *key,
    )
    await world.rows(
        "INSERT INTO code_index_files (source_id, repo_key, snapshot, path, asset_id, "
        "revision_id) VALUES (%s, %s, %s, 'late', %s, %s)",
        *key,
        made.asset,
        made.ids["beta"],
    )
    async with world.env.connect() as conn:
        await jobs.complete(conn, job)
    assert told(await made.remove("beta", "retag", expected="0" * 64)) == (2, 0, None)
    assert await world.rows("SELECT count(*) FROM code_index_files") == [(0,)]
