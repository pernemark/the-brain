"""The index, its alias and its mapping on a real node (M08-3 criteria 2 and 3)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from brain.search import index_mapping_policy as mapping
from brain.search.search_errors import IndexStale
from brain.testing.fake_embedder import FakeEmbedder
from tests.search.support import Recording, World


def _text() -> dict[str, Any]:
    return {
        "type": "text",
        "analyzer": "standard",
        "fields": {"exact": {"type": "text", "analyzer": "brain_exact"}},
    }


KEYWORD = {"type": "keyword"}
FIELDS: dict[str, Any] = {
    "asset_id": KEYWORD,
    "revision_id": KEYWORD,
    "extraction_id": KEYWORD,
    "chunk": {"type": "integer"},
    "anchors": KEYWORD,
    "starts": {"type": "integer", "index": False, "doc_values": False},
    "title": _text(),
    "path": _text(),
    "headings": _text(),
    "body": _text(),
    "perm_terms": KEYWORD,
    "perm_source": KEYWORD,
    "perm_evidence": KEYWORD,
    "perm_version": {"type": "integer"},
    "perm_fresh_until": {"type": "long"},
}


@pytest.mark.anyio
@pytest.mark.parametrize("dimension", [None, 8, 16])
async def test_the_first_job_creates_the_index_and_alias(
    world: World, dimension: int | None
) -> None:
    source = await world.source()
    await world.add(source, "a.md")
    embedder = None if dimension is None else FakeEmbedder(dimension)
    await world.run(source, embedder)

    tag = "kw" if embedder is None else embedder.space.key
    name = await world.index()
    assert await world.indexes() == [name]
    space_key = None if embedder is None else tag
    assert mapping.is_current_index(world.alias, space_key, name)
    made = (await world.call("GET", f"/{name}/_mapping")).json()[name]["mappings"]
    expected = dict(FIELDS)
    if embedder is not None:
        method = {"name": "hnsw", "engine": "lucene", "space_type": "cosinesimil"}
        found = made["properties"]["vector"]["method"]
        assert found.pop("parameters", {}) == {}  # the node adds an empty one
        expected["vector"] = {"type": "knn_vector", "dimension": dimension, "method": method}
        expected.update(space_key=KEYWORD, embed_model=KEYWORD, embed_version=KEYWORD)
    assert made == {
        "dynamic": "strict",
        "_meta": {
            "mapping_version": 2,
            "space_key": None if embedder is None else tag,
            "terms_version": 1,
        },
        "properties": expected,
    }
    settings = (await world.call("GET", f"/{name}/_settings")).json()[name]["settings"]["index"]
    assert (settings["number_of_shards"], settings["number_of_replicas"]) == ("1", "0")
    assert settings.get("knn") == (None if embedder is None else "true")


@pytest.mark.anyio
async def test_two_jobs_started_together_create_one_index(world: World) -> None:
    sources = [await world.source(), await world.source()]
    for source in sources:
        await world.add(source, "a.md")
    await asyncio.gather(*(world.run(source) for source in sources))
    name = await world.index()
    assert await world.indexes() == [name]
    assert mapping.is_current_index(world.alias, None, name)
    assert len(await world.documents()) == 2


async def _state(world: World, index: str) -> tuple[dict[str, Any], dict[Any, Any]]:
    return await world.documents(index), await world.entries()


@pytest.mark.anyio
@pytest.mark.parametrize("how", ["other-index", "space", "mapping-version", "no-generation", "two"])
async def test_a_stale_index_is_refused_and_untouched(world: World, how: str) -> None:
    source = await world.source()
    await world.add(source, "a.md")
    embedder = FakeEmbedder(8)
    await world.run(source, embedder)
    name = await world.index()
    target = name
    if how in ("no-generation", "two"):
        base = mapping.index_name(world.alias, embedder.space)
        other = base if how == "no-generation" else base + "-g20000101000000000000"
        await world.call("PUT", f"/{other}", mapping.index_body(embedder.space, 0))
        actions = [{"add": {"index": other, "alias": world.alias}}]
        if how == "no-generation":
            actions.insert(0, {"remove": {"index": name, "alias": world.alias}})
            target = other
        await world.call("POST", "/_aliases", {"actions": actions})
    elif how == "other-index":
        target = f"{world.alias}-other"
        await world.call("PUT", f"/{target}", mapping.index_body(embedder.space, 0))
        swap = [
            {"remove": {"index": name, "alias": world.alias}},
            {"add": {"index": target, "alias": world.alias}},
        ]
        await world.call("POST", "/_aliases", {"actions": swap})
    else:
        meta = {"mapping_version": 2, "space_key": embedder.space.key, "terms_version": 1}
        meta["space_key" if how == "space" else "mapping_version"] = (
            FakeEmbedder(16).space.key if how == "space" else 1
        )
        await world.call("PUT", f"/{name}/_mapping", {"_meta": meta})
    await world.add(source, "b.md")
    before = await _state(world, target)
    transport = Recording()
    with pytest.raises(IndexStale):
        await world.run(source, embedder, transport)
    assert await _state(world, target) == before
    assert all(request.startswith("GET ") for request in transport.requests)
