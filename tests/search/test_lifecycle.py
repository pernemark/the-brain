"""Only current fetched revisions of live assets; rewrites and reruns (M08-3 criteria 7, 9)."""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

import pytest

from brain.search import chunks_calc
from brain.search.index_content import Content, asset_content
from brain.testing.fake_embedder import FakeEmbedder
from tests.search.support import Recording, World, bodies, lines


@pytest.mark.anyio
async def test_deleted_and_unfetched_assets_leave_the_index(world: World) -> None:
    source = await world.source()
    deleted = await world.add(source, "deleted")
    unfetched = await world.add(source, "unfetched")
    kept = await world.add(source, "kept")
    await world.run(source)
    await world.delete(source, "deleted")
    await world.add(source, "unfetched", status="denied", kind="changed", principals=None)
    await world.run(source)
    assert [d["asset_id"] for d in (await world.documents()).values()] == [str(kept)]
    assert set(await world.entries()) == {kept}
    assert deleted != unfetched


@pytest.mark.anyio
async def test_only_the_current_revision_is_indexed(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("old text"))
    await world.add(source, "a", lines("new text"), kind="changed")
    await world.run(source)
    assert bodies(await world.of(asset)) == ["new text"]
    assert len(await world.documents()) == 1


@pytest.mark.anyio
async def test_a_disabled_or_unknown_source_is_nothing_to_do(world: World) -> None:
    source = await world.source(enabled=False)
    await world.add(source, "a")
    transport = Recording()
    await world.run(source, FakeEmbedder(), transport)
    await world.run(uuid4(), FakeEmbedder(), transport)
    assert transport.requests == []


@pytest.mark.anyio
async def test_a_rewrite_leaves_no_old_chunk(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 5)
    source = await world.source()
    asset = await world.add(source, "a", lines("one", "two", "three"))
    await world.run(source)
    assert len(await world.of(asset)) == 3
    await world.add(source, "a", lines("four"), kind="changed")
    transport = Recording()
    await world.run(source, None, transport)
    assert bodies(await world.of(asset)) == ["four"]
    assert (await world.entries())[asset]["chunks"] == 1
    assert transport.deleted() == [f"{asset}:1", f"{asset}:2"]  # by the write itself, not a sweep
    assert not transport.swept()


@pytest.mark.anyio
async def test_an_item_that_goes_during_its_rewrite_leaves_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleted after its content was read, before it is written."""
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 5)
    source = await world.source()
    asset = await world.add(source, "a", lines("one", "two"))
    await world.run(source)
    await world.add(source, "a", lines("four"), kind="changed")

    async def gone(*args: Any) -> Content:
        content = await asset_content(*args)
        await world.delete(source, "a")
        return content

    monkeypatch.setattr("brain.search.index_job.asset_content", gone)
    transport = Recording()
    await world.run(source, None, transport)
    assert await world.of(asset) == []
    assert await world.entries() == {}
    assert transport.deleted() == [f"{asset}:0", f"{asset}:1"]  # by the write itself, not a sweep
    assert not transport.swept()


@pytest.mark.anyio
async def test_a_new_link_or_title_rewrites(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", title="Before", link=None)
    await world.run(source)
    revision = (await world.rows("SELECT current_revision_id FROM assets"))[0][0]
    await world.link(asset, revision, lines("now extracted"), "extracted")
    await world.run(source)
    assert bodies(await world.of(asset)) == ["now extracted"]
    await world.execute("UPDATE assets SET title = 'After' WHERE id = %s", asset)
    await world.run(source)
    assert [d["title"] for d in await world.of(asset)] == ["After"]


@pytest.mark.anyio
async def test_a_rerun_with_no_change_sends_two_reads_and_counts(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    embedder = FakeEmbedder()
    await world.run(source, embedder)
    calls = len(embedder.calls)
    gets = len(world.store.gets)
    transport = Recording()
    await world.run(source, embedder, transport)
    name = (await world.indexes())[0]
    assert transport.requests == [
        f"GET /{world.alias}/_alias/{world.alias}",
        f"GET /{name}/_mapping",
        *await world.counted(),
    ]
    assert (len(embedder.calls), len(world.store.gets)) == (calls, gets)


@pytest.mark.anyio
async def test_the_same_catalog_gives_the_same_bulk_bytes(world: World) -> None:
    """But for the version, which each call has of its own (M12-75)."""
    source = await world.source()
    await world.add(source, "a")
    first, second = Recording(), Recording()
    await world.run(source, FakeEmbedder(8), first)
    await world.execute("DELETE FROM search_index_entries")
    await world.run(source, FakeEmbedder(8), second)
    sent = [
        [re.sub(rb'"version":\d+', b"", body) for body in bodies if body.startswith(b'{"index"')]
        for bodies in (first.bodies, second.bodies)
    ]
    assert sent[0] == sent[1] != []
