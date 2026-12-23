"""M09-13: inference keeps candidates and reviews across revisions (criteria 1 and 3 to 6).

Real PostgreSQL, the fake content store, extractor and embedder, synthetic documents and claims.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.relationships import infer_job, inference_store, store
from brain.testing import services
from brain.testing.fake_embedder import FakeEmbedder
from brain.testing.postgres import temporary_database
from tests.relationships.inference_world import (
    OTHER_TOPIC,
    TOPIC,
    TOPIC_TOO,
    InferWorld,
    embedder,
)
from tests.relationships.support import claim

pytestmark = pytest.mark.anyio

T = [f"url:example.test/{n}" for n in range(1, 3)]
FIRST_ANCHOR_QUERY = "ORDER BY e.id LIMIT 1"  # the last statement of co_reference scoring

Doc = tuple[UUID, UUID]


@pytest.fixture
def world() -> Iterator[InferWorld]:
    with temporary_database(services.database_url()) as url:
        yield InferWorld(url)


async def rows_of(world: InferWorld, asset: UUID) -> list[UUID]:
    found = await world.rows(
        "SELECT revision_id FROM relationship_inferences WHERE asset_id = %s", asset
    )
    return [row[0] for row in found]


async def review(world: InferWorld, subject: UUID, status: str) -> None:
    ((evidence,),) = await world.rows(
        "SELECT e.id FROM relationship_evidence e JOIN relationships r "
        "ON r.id = e.relationship_id WHERE r.subject_asset_id = %s "
        "AND e.method IN ('co_reference', 'embedding')",
        subject,
    )
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        assert await store.set_review(conn, evidence, status)


async def statuses(world: InferWorld, subject: UUID) -> list[str]:
    return [row[3] for row in await world.candidates(subject)]


@pytest.mark.parametrize("method", ["embedding", "co_reference"])
async def test_content_that_goes_back_keeps_its_candidates(world: InferWorld, method: str) -> None:
    source = await world.source()
    model: FakeEmbedder | None = embedder() if method == "embedding" else None
    other = await world.revision(source, "b", "b1", TOPIC_TOO)

    async def current(source_revision: str, text: str) -> Doc:
        doc = await world.revision(source, "a", source_revision, text)
        await world.extract(source)
        if method == "co_reference":  # what the link job records for this revision
            # One line for both, so the anchor of a candidate does not depend on row ids.
            keys = T if source_revision == "a" else []
            await world.say(*doc, *(claim(doc[0], k, line=1) for k in keys))
        return doc

    await world.extract(source)
    if method == "co_reference":
        await world.names(*other, *T)

    first = await current("a", TOPIC)
    await world.infer(source, model)
    at_a = await world.candidates(first[0])
    assert [(r[0], r[1]) for r in at_a] == [(f"asset:{other[0]}", method)]
    assert await rows_of(world, first[0]) == [first[1]]

    changed = await current("b", OTHER_TOPIC)
    await world.infer(source, model)
    assert await world.candidates(first[0]) == []
    assert await rows_of(world, first[0]) == [changed[1]]

    back = await current("a", TOPIC)
    assert back == first  # the catalog reuses the revision row
    await world.infer(source, model)
    assert await world.candidates(first[0]) == at_a
    assert await rows_of(world, first[0]) == [first[1]]


async def reviewed_pair(world: InferWorld, status: str = "confirmed") -> tuple[UUID, Doc]:
    """A source whose subject "a" has a reviewed ``co_reference`` candidate."""
    source = await world.source()
    subject = await world.doc(source, "a")
    other = await world.doc(source, "b")
    await world.names(*subject, *T)
    await world.names(*other, *T)
    await world.infer(source, None)
    await review(world, subject[0], status)
    return source, subject


async def pending(world: InferWorld, source: UUID) -> list[Any]:
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        return await inference_store.pending_page(
            conn,
            source,
            None,
            space_key=None,
            method_version=infer_job.METHOD_VERSION,
            limit=10,
        )


async def test_unlinked_revision_is_not_inferred(world: InferWorld) -> None:
    source, old = await reviewed_pair(world)
    new = await world.doc(source, "a", "changed")
    assert await pending(world, source) == []
    before = await world.snapshot()
    await world.infer(source, None, linked=False)
    assert await world.snapshot() == before
    assert await statuses(world, old[0]) == ["confirmed"]
    await world.names(*new, *T)
    await world.infer(source, None)
    assert await statuses(world, new[0]) == ["confirmed"]
    assert await rows_of(world, new[0]) == [new[1]]


async def test_link_record_gone_before_the_write(world: InferWorld) -> None:
    source, _ = await reviewed_pair(world)
    new = await world.doc(source, "a", "changed")
    await world.names(*new, *T)
    await world.link_records(source)
    before = await world.snapshot()

    async def forget() -> None:
        async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
            await conn.execute("DELETE FROM relationship_links WHERE revision_id = %s", (new[1],))

    world.hooked.marker = FIRST_ANCHOR_QUERY
    world.hooked.after = forget
    await world.infer(source, None, linked=False)
    assert world.hooked.after is None  # the row was deleted after the subject was scored
    assert await world.snapshot() == before
    await world.infer(source, None)
    assert await world.inference(new[1]) is not None
    assert await statuses(world, new[0]) == ["confirmed"]


async def test_evidence_and_inference_row_commit_together(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _ = await reviewed_pair(world)
    new = await world.doc(source, "a", "changed")
    await world.names(*new, *T)
    before = await world.snapshot()

    async def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("between the writes")

    with monkeypatch.context() as patched:
        patched.setattr(inference_store, "put_inference", fail)
        with pytest.raises(RuntimeError, match="between the writes"):
            await world.infer(source, None)
    assert await world.snapshot() == before
    await world.infer(source, None)
    assert await world.inference(new[1]) is not None
    assert await statuses(world, new[0]) == ["confirmed"]


async def test_upgrade_infers_every_asset_again(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    model = embedder()
    other = await world.revision(source, "b", "b1", TOPIC_TOO)
    first = await world.revision(source, "a", "a", TOPIC)
    await world.extract(source)
    columns = (
        "revision_id, asset_id, space_key, extraction_id, targets_digest, method_version, "
        "inferred_at"
    )
    with monkeypatch.context() as patched:  # the state an M09-9 worker leaves
        patched.setattr(infer_job, "METHOD_VERSION", 1)
        await world.infer(source, model)
        await review(world, other[0], "confirmed")
        ((*old_row,),) = await world.rows(
            f"SELECT {columns} FROM relationship_inferences WHERE asset_id = %s", first[0]
        )
        await world.revision(source, "a", "b", OTHER_TOPIC)
        await world.extract(source)
        await world.infer(source, model)
    await world.revision(source, "a", "a", TOPIC)
    await world.execute(
        f"INSERT INTO relationship_inferences ({columns}) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        *old_row,
    )
    assert len(await rows_of(world, first[0])) == 2
    assert await world.candidates(first[0]) == []
    assert await statuses(world, other[0]) == ["confirmed"]

    await world.infer(source, model)
    assert [r[0] for r in await world.candidates(first[0])] == [f"asset:{other[0]}"]
    assert await rows_of(world, first[0]) == [first[1]]
    assert await statuses(world, other[0]) == ["confirmed"]
