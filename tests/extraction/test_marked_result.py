"""What the ``extract`` job reads of a revision that is marked as having lost its result, and of one
that is not (M12-92; asked for by the Agent review of PR #754, M12-94 criterion 4). Real PostgreSQL,
the fake store and adapters. Synthetic data only."""

from __future__ import annotations

from uuid import UUID

import pytest

from brain.core.content_store import ContentStoreUnavailable, object_key
from brain.extraction import extraction_store
from brain.extraction.records import extraction_for
from tests.extraction.job_support import Adapter, World, document

pytestmark = pytest.mark.anyio


async def mark(world: World, revision: UUID) -> str:
    """Mark the revision's link as the index job does; the hash of the result it names."""
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
        assert record is not None
        assert record.extraction_id is not None
        assert record.result_hash is not None
        await extraction_store.mark_lost(conn, revision, record.extraction_id)
    return record.result_hash


@pytest.mark.parametrize("how", ["gone", "damaged"])
async def test_a_lost_result_of_a_fallback_candidate_is_made_again(world: World, how: str) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    primary, fallback = Adapter(fails="corrupt"), Adapter("second")
    await world.run(source, primary, fallback)
    result = await mark(world, revision)
    whole = await world.store.get(result)
    if how == "gone":
        await world.store._remove(object_key(result))
    else:
        world.store.overwrite(result, b"not what was stored")

    await world.run(source, primary, fallback)

    assert await world.store.get(result) == whole
    assert await world.stalls() == {}
    assert (await world.links())[revision][0] == "extracted"
    assert (len(primary.calls), len(fallback.calls)) == (1, 2)


async def test_no_result_is_read_of_a_revision_that_is_not_marked(world: World) -> None:
    source = await world.source()
    await world.add(source, "a", document("same"))
    adapter = Adapter()
    await world.run(source, adapter)
    _, again = await world.add(source, "b", document("same"))
    world.store.gets.clear()

    await world.run(source, adapter)

    assert (await world.links())[again][0] == "extracted"
    assert world.store.gets == []


async def test_a_store_that_does_not_answer_for_a_marked_result_fails_the_job(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    adapter = Adapter()
    await world.run(source, adapter)
    result = await mark(world, revision)

    async def get(content_hash: str) -> bytes:
        assert content_hash == result
        raise ContentStoreUnavailable

    monkeypatch.setattr(world.store, "get", get)
    with pytest.raises(ContentStoreUnavailable):
        await world.run(source, adapter)

    assert (await world.links())[revision][2] == extraction_store.LOST
    assert await world.stalls() == {}
    assert len(adapter.calls) == 1
