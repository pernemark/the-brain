"""M09-15: a subject whose extraction result cannot be read now is set aside by the infer job
(criteria 1 to 8 and 10). Real PostgreSQL, the fake content store and embedder; synthetic content
only."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.content_store import ContentStoreUnavailable
from brain.core.embeddings import EmbeddingsFailed
from brain.relationships import embedding_inference, infer_job, inference_store, store
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.extraction.job_support import OTHER, World, job
from tests.relationships.inference_world import (
    OTHER_TOPIC,
    TOPIC,
    TOPIC_TOO,
    InferWorld,
    embedder,
)
from tests.relationships.link_world import HTML, LinkWorld

pytestmark = pytest.mark.anyio

T = [f"url:example.test/{n}" for n in range(1, 5)]
TRIGGERS = ["new_space", "changed_targets"]
NEXT_VERSION = infer_job.METHOD_VERSION + 1

Doc = tuple[UUID, UUID]


@pytest.fixture
def world() -> Iterator[InferWorld]:
    with temporary_database(services.database_url()) as url:
        yield InferWorld(url)


def key(doc: Doc) -> str:
    return f"asset:{doc[0]}"


async def result_hash(world: World, revision: UUID) -> str:
    ((found,),) = await world.rows(
        "SELECT e.result_hash FROM revision_extractions l JOIN extractions e "
        "ON e.id = l.extraction_id WHERE l.revision_id = %s",
        revision,
    )
    return str(found)


class Loss:
    """The result of one revision, lost in one of three ways, and brought back."""

    def __init__(self, world: World, content_hash: str, data: bytes) -> None:
        self.world, self.hash, self.data = world, content_hash, data
        self.now = content_hash

    async def back(self) -> None:
        if self.now != self.hash:
            await self._point(self.now, self.hash)
        await self.world.store.put(self.data, "text/plain")

    async def _point(self, old: str, new: str) -> None:
        await self.world.execute(
            "UPDATE extractions SET result_hash = %s WHERE result_hash = %s", new, old
        )
        self.now = new


async def lose(world: World, revision: UUID, how: str = "missing") -> Loss:
    content_hash = await result_hash(world, revision)
    loss = Loss(world, content_hash, await world.store.get(content_hash))
    if how == "missing":
        await world.store.delete(content_hash)
    elif how == "damaged":
        world.store.overwrite(content_hash, b"other bytes")
    else:
        garbage = await world.store.put(b"not an extraction result", "text/plain")
        await loss._point(content_hash, garbage.content_hash)
    world.store.gets.clear()
    return loss


async def state(world: World, doc: Doc) -> list[list[tuple[Any, ...]]]:
    """Every column of the subject's edges, evidence, inference rows and vectors."""
    return [
        await world.rows("SELECT * FROM relationships WHERE subject_asset_id = %s", doc[0]),
        await world.rows(
            "SELECT e.* FROM relationship_evidence e JOIN relationships r "
            "ON r.id = e.relationship_id WHERE r.subject_asset_id = %s ORDER BY e.id",
            doc[0],
        ),
        await world.rows("SELECT * FROM relationship_inferences WHERE asset_id = %s", doc[0]),
        await world.rows(
            "SELECT * FROM relationship_vectors WHERE asset_id = %s ORDER BY space_key", doc[0]
        ),
    ]


def set_aside(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.__dict__["fields"] for r in caplog.records if r.getMessage() == "inference_set_aside"]


async def confirm(world: InferWorld, subject: UUID) -> None:
    found = await world.rows(
        "SELECT e.id FROM relationship_evidence e JOIN relationships r "
        "ON r.id = e.relationship_id WHERE r.subject_asset_id = %s "
        "AND e.method IN ('co_reference', 'embedding')",
        subject,
    )
    assert found
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        for (evidence,) in found:
            assert await store.set_review(conn, evidence, "confirmed")


async def reviewed(world: InferWorld) -> tuple[UUID, Doc, Doc]:
    """A source whose "a" has a confirmed candidate to "b" of either method."""
    source = await world.source()
    a = await world.doc(source, "a", TOPIC)
    b = await world.doc(source, "b", TOPIC_TOO)
    await world.extract(source)
    await world.names(*a, *T[:2])
    await world.names(*b, *T[:3])
    await world.infer(source, embedder())
    await confirm(world, a[0])
    assert await reviews(world, a) == [
        (key(b), "co_reference", "confirmed"),
        (key(b), "embedding", "confirmed"),
    ]
    return source, a, b


async def reviews(world: InferWorld, doc: Doc) -> list[tuple[str, str, str]]:
    return [(row[0], row[1], row[3]) for row in await world.candidates(doc[0])]


async def make_pending(world: InferWorld, doc: Doc, trigger: str) -> str:
    """Why "a" is inferred again; the version of the embedder of the next runs. The changed
    targets change the score of its ``co_reference`` candidate too."""
    if trigger == "new_space":
        return "2"
    await world.names(*doc, *T[:3])
    return "1"


# ---- criteria 1 to 3 -----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["missing", "damaged", "undecodable"])
@pytest.mark.parametrize("trigger", TRIGGERS)
async def test_an_unreadable_result_changes_nothing_until_it_is_back(
    world: InferWorld, caplog: pytest.LogCaptureFixture, trigger: str, how: str
) -> None:
    source, a, b = await reviewed(world)
    model = embedder(await make_pending(world, a, trigger))
    loss = await lose(world, a[1], how)
    before = await state(world, a)
    await world.infer(source, model)
    assert await state(world, a) == before
    expected = {
        "source_id": str(source),
        "revision_id": str(a[1]),
        "reason": "result_unreadable",
    }
    assert set_aside(caplog) == [expected]
    assert world.store.gets.count(loss.now) == 1  # read once in a run

    # Still lost: a second run changes nothing at all.
    everything = await world.snapshot()
    await world.infer(source, model)
    assert await world.snapshot() == everything
    assert set_aside(caplog) == [expected] * 2

    await loss.back()
    await world.infer(source, model)
    assert await reviews(world, a) == [
        (key(b), "co_reference", "confirmed"),
        (key(b), "embedding", "confirmed"),
    ]
    row = await world.inference(a[1])
    assert row is not None
    assert (row[0], row[3]) == (model.space.key, infer_job.METHOD_VERSION)
    assert await state(world, a) != before
    everything = await world.snapshot()
    await world.infer(source, model)
    assert await world.snapshot() == everything
    assert len(set_aside(caplog)) == 2


# ---- criterion 4 ---------------------------------------------------------------------------


async def test_a_new_html_revision_with_a_lost_result(caplog: pytest.LogCaptureFixture) -> None:
    with temporary_database(services.database_url()) as url:
        world = LinkWorld(url)
        web = await world.connector("web")
        infer = infer_job.build_handler(world.env, embedder())

        async def page(text: str) -> Doc:
            content = f"<html><body><p>{text}</p></body></html>\n"
            path = "example.org/a.html"
            return await world.page(web, path, content, media_type=HTML, url=f"https://{path}")

        async def row(revision: UUID) -> list[tuple[Any, ...]]:
            return await world.rows(
                "SELECT 1 FROM relationship_inferences WHERE revision_id = %s", revision
            )

        old = await page(TOPIC)
        await world.sync(web)
        await infer(job(web))
        assert await row(old[1])
        new = await page(OTHER_TOPIC)
        await world.extract(web)
        loss = await lose(world, new[1])
        await world.link(web)  # an HTML page is parsed from its source
        assert await world.parses(new[1]) is not None
        await infer(job(web))
        assert not await row(new[1])
        assert [f["revision_id"] for f in set_aside(caplog)] == [str(new[1])]
        await loss.back()
        await infer(job(web))
        assert await row(new[1])


# ---- criterion 5 ---------------------------------------------------------------------------


@pytest.mark.parametrize("stored_vector", [False, True])
async def test_set_aside_subjects_do_not_hold_up_the_others(
    world: InferWorld,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    stored_vector: bool,
) -> None:
    source, peers = await world.source(), await world.source()
    for name in ("x", "y"):  # with vectors in another source, so that each scan compares two
        await world.doc(peers, name, TOPIC)
    await world.extract(peers)
    await world.infer(peers, embedder())
    made = [await world.doc(source, f"d{n}", TOPIC, f"only{n}") for n in range(4)]
    await world.extract(source)
    if stored_vector:
        await world.infer(source, embedder())
        monkeypatch.setattr(infer_job, "METHOD_VERSION", NEXT_VERSION)
    *bad, good = sorted(made, key=lambda doc: doc[1])
    for doc in bad:
        await lose(world, doc[1])
    before = [await state(world, doc) for doc in bad]

    scans: list[UUID] = []
    real = embedding_inference.nearest

    async def nearest(conn: Any, space_key: str, asset_id: UUID, vector: Any) -> Any:
        scans.append(asset_id)
        return await real(conn, space_key, asset_id, vector)

    monkeypatch.setattr(embedding_inference, "nearest", nearest)
    monkeypatch.setattr(infer_job, "PAGE", 2)
    monkeypatch.setattr(infer_job, "MAX_COMPARISONS", 1)
    await world.infer(source, embedder())
    row = await world.inference(good[1])
    assert row is not None
    assert row[3] == infer_job.METHOD_VERSION
    assert len(await world.candidates(good[0], "embedding")) >= 2
    assert scans == [good[0]]  # a set-aside subject costs no comparison
    assert [await state(world, doc) for doc in bad] == before
    assert [f["revision_id"] for f in set_aside(caplog)] == [str(doc[1]) for doc in bad]


# ---- criterion 6 ---------------------------------------------------------------------------


async def test_a_revision_without_text_is_inferred_as_before(
    world: InferWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source = await world.source()
    blank = await world.add(source, "blank", b"layout lines\n")
    failed = await world.add(source, "failed", b"fail corrupt\n")
    no_extractor = await world.doc(source, "other", TOPIC, media_type=OTHER)
    await world.extract(source)
    no_record = await world.doc(source, "late", TOPIC)
    outcomes = {revision: found[0] for revision, found in (await world.links()).items()}
    assert outcomes == {
        blank[1]: "extracted",
        failed[1]: "failed",
        no_extractor[1]: "no_extractor",
    }
    await world.infer(source, embedder())
    assert await world.inferred() == {d[1] for d in (blank, failed, no_extractor, no_record)}
    assert await world.vectors() == []
    assert set_aside(caplog) == []


async def test_without_an_embedder_a_lost_result_is_not_read(
    world: InferWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source, a, b = await reviewed(world)
    await lose(world, a[1])
    await world.infer(source, None)
    row = await world.inference(a[1])
    assert row is not None
    assert row[0] is None
    assert await reviews(world, a) == [(key(b), "co_reference", "confirmed")]
    assert world.store.gets == []
    assert set_aside(caplog) == []


# ---- criterion 7 ---------------------------------------------------------------------------


@pytest.mark.parametrize("trigger", TRIGGERS)
@pytest.mark.parametrize("failure", ["store", "embedder", "database_read", "database_write"])
async def test_an_outage_still_fails_the_job(
    world: InferWorld,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    trigger: str,
    failure: str,
) -> None:
    source, a, _ = await reviewed(world)
    model = embedder(await make_pending(world, a, trigger))
    await world.delete(source, "b")  # "a" is the only pending subject
    expected: type[Exception] = psycopg.OperationalError

    async def unavailable(*args: Any) -> Any:
        raise ContentStoreUnavailable

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise psycopg.OperationalError("connection lost")

    if failure == "store":
        expected = ContentStoreUnavailable
        monkeypatch.setattr(world.store, "get", unavailable)
    elif failure == "embedder":
        expected = EmbeddingsFailed
        if trigger == "changed_targets":  # the vector is there: only a new one asks the embedder
            await world.execute("DELETE FROM relationship_vectors WHERE asset_id = %s", a[0])
        model.fail_next("unavailable")
    elif failure == "database_read":
        monkeypatch.setattr(infer_job, "extraction_for", broken)
    else:
        monkeypatch.setattr(inference_store, "put_inference", broken)
    edges, evidence, row, vectors = await state(world, a)
    with pytest.raises(expected):
        await world.infer(source, model)
    now = await state(world, a)
    assert now[:3] == [edges, evidence, row]
    if failure != "database_write":  # else a vector made before the write is kept, as today
        assert now[3] == vectors
    assert set_aside(caplog) == []


# ---- criterion 8 ---------------------------------------------------------------------------


@pytest.mark.parametrize("stored_vector", [False, True])
async def test_the_log_names_ids_and_a_reason_only(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, stored_vector: bool
) -> None:
    caplog.set_level(logging.DEBUG)
    with temporary_database(services.database_url()) as url:
        world = LinkWorld(url)
        repo = await world.connector()
        _, revision = await world.page(
            repo, "o/r/CANARYPATH.txt", "canarycontent\n", title="CANARYTITLE"
        )
        await world.sync(repo)
        infer = infer_job.build_handler(world.env, embedder())
        if stored_vector:
            await infer(job(repo))
            monkeypatch.setattr(infer_job, "METHOD_VERSION", NEXT_VERSION)
        await lose(world, revision)
        caplog.clear()
        await infer(job(repo))
    assert set_aside(caplog) == [
        {"source_id": str(repo), "revision_id": str(revision), "reason": "result_unreadable"}
    ]
    (record,) = [r for r in caplog.records if r.getMessage() == "inference_set_aside"]
    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    logged = " ".join(str(r.__dict__) + r.getMessage() for r in caplog.records).lower()
    assert "canary" not in logged


# ---- criterion 10 --------------------------------------------------------------------------


async def test_a_candidate_lost_before_this_version_comes_back(world: InferWorld) -> None:
    source, a, b = await reviewed(world)
    # What the defect left: a row of version 2 with the record's id, no candidate, no vector.
    await world.execute("UPDATE relationship_inferences SET method_version = 2")
    await world.execute(
        "DELETE FROM relationship_evidence WHERE evidence_asset_id = %s AND method = 'embedding'",
        a[0],
    )
    await world.execute("DELETE FROM relationship_vectors WHERE asset_id = %s", a[0])
    assert await world.keys(a[0], "embedding") == set()
    await world.infer(source, embedder())
    assert await reviews(world, a) == [
        (key(b), "co_reference", "confirmed"),
        (key(b), "embedding", "candidate"),  # the lost review does not come back
    ]
