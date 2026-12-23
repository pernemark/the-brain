"""M09-13 criteria 2 and 8: reviews survive a new revision under the registered handlers, run
through the worker. M09-14 criterion 10, M09-15 criteria 5 and 8: set-aside revisions. Real
PostgreSQL and the embeddings stand-in; synthetic data only."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import AsyncIterator
from uuid import UUID

import psycopg
import pytest

from brain.core.content_store import hash_bytes
from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.relationships import infer_job, link_job, store
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.relationships import pipeline_corpus as corpus
from tests.relationships.pipeline_world import PipelineWorld, pipeline_world

pytestmark = pytest.mark.anyio


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PipelineWorld]:
    with temporary_database(services.database_url()) as url:
        async with pipeline_world(url, monkeypatch) as made:
            await made.settle()
            yield made


async def ticket_rows(world: PipelineWorld, method: str) -> list[tuple[object, ...]]:
    """(evidence revision, review status) of the ticket's candidate to the limits page."""
    return await world.rows(
        "SELECT e.evidence_revision_id, e.review_status FROM relationship_evidence e "
        "JOIN relationships r ON r.id = e.relationship_id "
        "WHERE r.subject_asset_id = %s AND r.object_asset_id = %s AND e.method = %s",
        await world.asset(corpus.TICKET),
        await world.asset(corpus.LIMITS),
        method,
    )


def change_ticket(world: PipelineWorld) -> None:
    (item,) = corpus.CORPUS["tracker"]
    content = item.content.replace("monthly", "daily")
    assert content != item.content
    world.put("tracker", dataclasses.replace(item, content=content))


@pytest.mark.parametrize("status", ["confirmed", "rejected"])
@pytest.mark.parametrize("method", ["embedding", "co_reference"])
async def test_review_survives_a_new_revision(
    world: PipelineWorld, method: str, status: str
) -> None:
    ((old_revision, _),) = await ticket_rows(world, method)
    ((evidence,),) = await world.rows(
        "SELECT e.id FROM relationship_evidence e JOIN relationships r "
        "ON r.id = e.relationship_id WHERE r.subject_asset_id = %s "
        "AND r.object_asset_id = %s AND e.method = %s",
        await world.asset(corpus.TICKET),
        await world.asset(corpus.LIMITS),
        method,
    )
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        assert await store.set_review(conn, evidence, status)
    change_ticket(world)
    await world.run("sync", "tracker")
    ((revision, kept),) = await ticket_rows(world, method)
    assert revision != old_revision
    assert kept == status
    # The evidence of this method only, so that the other method's defect cannot fail this case.
    evidence_of_method = "SELECT * FROM relationship_evidence WHERE method = %s ORDER BY id"
    before = await world.rows(evidence_of_method, method)
    await world.run("sync", "tracker")
    assert await world.rows(evidence_of_method, method) == before


async def test_one_run_enqueues_extract_link_and_inference_in_order(world: PipelineWorld) -> None:
    ((seen,),) = await world.rows("SELECT clock_timestamp()")
    change_ticket(world)
    await world.run("sync", "tracker")
    found = await world.rows(
        "SELECT kind FROM jobs WHERE created_at > %s "
        "AND kind IN ('extract', 'link_relationships', 'infer_relationships') "
        "ORDER BY created_at",
        seen,
    )
    assert [kind for (kind,) in found] == ["extract", "link_relationships", "infer_relationships"]


async def test_a_set_aside_revision_does_not_stop_inference(
    world: PipelineWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M09-14 criterion 10: the link job completes, and inference follows in the same run."""
    content = corpus.ORDERS_POM_ONE_VERSION
    lost = hash_bytes(content.encode())
    real = link_job._link_source
    armed = True

    async def lose_then_link(env: Env, source_id: UUID) -> None:
        if armed:  # after the extract job, before the link job reads the blob
            await env.store.delete(lost)
        await real(env, source_id)

    monkeypatch.setattr(link_job, "_link_source", lose_then_link)
    pom_item = next(i for i in corpus.CORPUS["orders"] if i.path == corpus.POM)
    world.put("orders", dataclasses.replace(pom_item, content=content))
    readme = corpus.README_ITEM
    world.put("orders", dataclasses.replace(readme, content=readme.content + "\nMore.\n"))
    ((seen,),) = await world.rows("SELECT clock_timestamp()")
    await world.run("sync", "orders")

    async def inferred(path: str) -> bool:
        return bool(
            await world.rows(
                "SELECT 1 FROM relationship_inferences i JOIN assets a "
                "ON a.current_revision_id = i.revision_id WHERE a.id = %s",
                await world.asset(path),
            )
        )

    jobs_of_run = await world.rows(
        "SELECT kind, state, attempts, last_error FROM jobs WHERE created_at > %s "
        "AND kind IN ('link_relationships', 'infer_relationships') ORDER BY created_at",
        seen,
    )
    assert jobs_of_run == [
        ("link_relationships", "succeeded", 1, None),
        ("infer_relationships", "succeeded", 1, None),
    ]
    assert await inferred(corpus.README)
    assert not await inferred(corpus.POM)

    armed = False
    await world.env.store.put(content.encode(), "text/plain")
    await world.run("sync", "orders")
    assert await inferred(corpus.POM)


async def test_a_set_aside_subject_does_not_fail_the_infer_job(
    world: PipelineWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """M09-15 criteria 5 and 8: the infer job completes at its first attempt, with no error."""
    real = infer_job._infer_source
    path = f"{corpus.ORDERS_REPO}/CANARYPATH/CANARYTITLE.md"
    lost: list[tuple[str, bytes]] = []

    async def lose_then_infer(env: Env, embedder: Embedder | None, source_id: UUID) -> None:
        if not lost:  # after the link job, before the infer job reads the result
            ((result,),) = await world.rows(
                "SELECT e.result_hash FROM assets a JOIN revision_extractions l "
                "ON l.revision_id = a.current_revision_id "
                "JOIN extractions e ON e.id = l.extraction_id WHERE a.external_id = %s",
                path,
            )
            lost.append((result, await env.store.get(result)))
            await env.store.delete(result)
        await real(env, embedder, source_id)

    async def inferred(external_id: str) -> bool:
        return bool(
            await world.rows(
                "SELECT 1 FROM relationship_inferences i JOIN assets a "
                "ON a.current_revision_id = i.revision_id WHERE a.id = %s",
                await world.asset(external_id),
            )
        )

    monkeypatch.setattr(infer_job, "_infer_source", lose_then_infer)
    readme = corpus.README_ITEM
    world.put("orders", dataclasses.replace(readme, path=path, content="# CANARYCONTENT\n"))
    world.put("orders", dataclasses.replace(readme, content=readme.content + "\nMore.\n"))
    ((seen,),) = await world.rows("SELECT clock_timestamp()")
    caplog.set_level(logging.INFO)
    caplog.clear()
    await world.run("sync", "orders")
    assert await world.rows(
        "SELECT state, attempts, last_error FROM jobs WHERE created_at > %s "
        "AND kind = 'infer_relationships'",
        seen,
    ) == [("succeeded", 1, None)]
    assert await inferred(corpus.README)
    assert not await inferred(path)
    messages = [r.getMessage() for r in caplog.records]
    assert messages.count("inference_set_aside") == 1
    logged = " ".join(str(r.__dict__) for r in caplog.records).lower()
    assert "canary" not in logged

    await world.env.store.put(lost[0][1], "text/plain")
    await world.run("sync", "orders")
    assert await inferred(path)
