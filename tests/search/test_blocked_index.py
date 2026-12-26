"""The block that OpenSearch sets on a nearly full disk, on the real node (M12-87 criterion 1). Set
on indexes of the test's own, never on the cluster. Synthetic data only.

OpenSearch takes this block off again by itself while its disk has room, at a time of its own. So
each attempt looks afterwards whether the block is still there, and is made again if not. An attempt
that then went through can have replaced the index or deleted another, so each one prepares anew.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Final
from uuid import UUID, uuid4

import pytest

from brain.permissions.index_terms_policy import principal_term
from brain.search import index_mapping_policy as mapping
from brain.search import index_purge
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBlocked, SearchError
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search.support import ALICE, BOB, World, lines

pytestmark = pytest.mark.anyio

BLOCK: Final = "index.blocks.read_only_allow_delete"
Step = Callable[[], Awaitable[object]]


async def set_block(world: World, index: str, on: bool) -> None:
    answer = await world.call("PUT", f"/{index}/_settings", {BLOCK: True if on else None})
    # An attempt that the block did not stop can have deleted the index: nothing to take off then.
    assert answer.status_code == 200 or (not on and answer.status_code == 404), answer.text


async def is_blocked(world: World, index: str) -> bool:
    """Whether the block is still on ``index``; an index that is gone has none."""
    answer = await world.call("GET", f"/{index}/_settings?flat_settings=true")
    if answer.status_code == 404:
        return False
    assert answer.status_code == 200, answer.text
    return bool(answer.json()[index]["settings"].get(BLOCK) == "true")


async def while_blocked(
    world: World, prepare: Callable[[], Awaitable[str]], attempt: Step
) -> tuple[str, object]:
    """The index that was blocked, which ``prepare`` names, and the class of the error that ended
    ``attempt`` meanwhile."""
    for _ in range(3):
        index = await prepare()
        await set_block(world, index, True)
        ended: object = None
        try:
            try:
                await attempt()
            except SearchError as error:
                ended = type(error)
            held = await is_blocked(world, index)
        finally:
            await set_block(world, index, False)
        if held:
            return index, ended
    pytest.fail("the node took the block off during every attempt")


async def agreed(world: World) -> None:
    """The index holds what the ledger says, and no more."""
    documents = Counter(found["asset_id"] for found in (await world.documents()).values())
    entries = await world.entries()
    assert documents == Counter({str(asset): entry["chunks"] for asset, entry in entries.items()})


@pytest.mark.parametrize("what", ["write", "change", "removal"])
async def test_a_job_is_blocked_and_then_does_its_work(world: World, what: str) -> None:
    source = await world.source()
    await world.add(source, "kept", lines("kept words"))
    await world.run(source)
    made: list[tuple[UUID, str]] = []

    async def prepare() -> str:
        name = uuid4().hex
        asset = await world.add(source, name, lines("other words"))
        if what != "write":
            await world.run(source)
        if what == "change":
            await world.grant(asset, (BOB,))
        if what == "removal":
            await world.delete(source, name)
        made.append((asset, name))
        return await world.index()

    _, ended = await while_blocked(world, prepare, lambda: world.run(source))
    assert ended is IndexBlocked

    await world.run(source)

    asset = made[-1][0]
    found = await world.of(asset)
    if what == "removal":
        assert found == []
        assert asset not in await world.entries()
    else:
        term = principal_term(BOB if what == "change" else ALICE)
        assert [document["perm_terms"] for document in found] == [[term]]
    await agreed(world)


async def filled(world: World) -> UUID:
    source = await world.source()
    await world.add(source, "a", lines("needle words"))
    await world.run(source)
    return source


async def test_a_switch_is_blocked_and_the_next_rebuild_does_it(world: World) -> None:
    await filled(world)
    documents = await world.documents()

    old, ended = await while_blocked(world, world.index, lambda: r.rebuild(world))

    assert ended is IndexBlocked
    assert await world.indexes() == [old]
    report = await r.rebuild(world)
    assert await world.indexes() == [report.index] != [old]
    assert await world.documents() == documents
    await agreed(world)


async def test_the_deletion_beside_a_blocked_live_index(world: World) -> None:
    await filled(world)
    live, documents = await world.index(), await world.documents()
    left = f"{mapping.index_name(world.alias, None)}-g20000101000000000000"
    deleted: list[int] = []

    async def leave() -> str:
        if left not in await world.indexes():
            await q.create(world, left)
        return live

    async def purge() -> None:
        client = OpenSearchClient(world.settings)
        try:
            async with world.connect() as conn:
                deleted.append(await index_purge.purge_replaced(world.env, conn, client))
        finally:
            await client.aclose()

    assert await while_blocked(world, leave, purge) == (live, IndexBlocked)
    assert await world.indexes() == sorted([left, live])
    await purge()
    assert deleted[-1] == 1
    assert await world.indexes() == [live]
    assert await world.documents() == documents
    await agreed(world)
