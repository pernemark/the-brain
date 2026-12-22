"""The check of the document index (M08-9 criterion 12). Synthetic data only."""

from __future__ import annotations

from uuid import UUID

import pytest

from brain.permissions import collection_states
from brain.search import index_mapping_policy as mapping
from brain.search.index_rebuild import CheckReport
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import rebuild_support as support
from tests.search.support import Recording, World

pytestmark = pytest.mark.anyio


async def _rebuilt(world: World) -> tuple[UUID, UUID]:
    """Criterion 5's catalog, rebuilt; the enabled source and a live asset."""
    source, disabled = await world.source(), await world.source()
    collection = await world.collection(source)
    kept = await world.add(source, "kept")
    await world.add(source, "deleted")
    await world.add(source, "unfetched")
    await world.add(source, "retired", collection=collection)
    unknown = await world.add(source, "unknown")
    await world.add(disabled, "off")
    await world.run(source)
    await world.run(disabled)
    await world.grant(unknown, (), "unknown")
    await world.delete(source, "deleted")
    await world.add(source, "unfetched", status="denied", kind="changed", principals=None)
    async with world.connect() as conn:
        await collection_states.retire(conn, collection)
    await world.execute("UPDATE sources SET enabled = false WHERE id = %s", disabled)
    await support.rebuild(world)
    return source, kept


async def test_ok_and_the_check_changes_nothing(world: World) -> None:
    await _rebuilt(world)
    entries, reads = await world.entries(), len(world.store.gets)
    embedder, transport = FakeEmbedder(8), Recording()
    index = await world.index()
    report = await support.check(world, None, transport)
    assert report == CheckReport("ok", index, documents=2, indexed=2)
    assert all(r.startswith("GET ") for r in transport.requests)
    assert (await world.entries(), len(world.store.gets)) == (entries, reads)
    assert (await support.check(world, embedder)).state == "stale"
    assert embedder.calls == []


@pytest.mark.parametrize("change", ["evidence", "deletion"])
async def test_pending_until_a_job_runs(world: World, change: str) -> None:
    source, kept = await _rebuilt(world)
    if change == "evidence":
        await world.grant(kept, ("github:user/carol",))
    else:
        await world.delete(source, "kept")
    report = await support.check(world)
    assert (report.state, report.pending) == ("pending", 1)
    await world.run(source)
    assert (await support.check(world)).state == "ok"


async def test_a_missing_document_is_a_count(world: World) -> None:
    _, kept = await _rebuilt(world)
    gone = await world.call("DELETE", f"/{await world.index()}/_doc/{kept}:0")
    assert gone.status_code == 200, gone.text
    report = await support.check(world)
    assert (report.state, report.indexed, report.documents) == ("count", 1, 2)


async def test_no_index_and_stale(world: World) -> None:
    await _rebuilt(world)
    index = await world.index()
    remove = {"actions": [{"remove": {"index": index, "alias": world.alias}}]}
    await world.call("POST", "/_aliases", remove)
    assert await support.check(world) == CheckReport("no_index")
    other = mapping.index_name(world.alias, FakeEmbedder(8).space) + "-g20000101000000000000"
    await world.call("PUT", f"/{other}", mapping.index_body(FakeEmbedder(8).space, 0))
    await world.call(
        "POST", "/_aliases", {"actions": [{"add": {"index": other, "alias": world.alias}}]}
    )
    assert await support.check(world) == CheckReport("stale")
