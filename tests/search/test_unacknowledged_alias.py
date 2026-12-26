"""A ``200`` for an alias request that does not say it was acknowledged is no answer (M12-87,
first amendment): the request can still be carried out. OpenSearch says so when a node of a cluster
confirms too late; here the answer is scripted, over the real node. Synthetic data only.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import httpx
import pytest

from brain.config import Settings
from brain.search import index_mapping_policy as mapping
from brain.search import index_purge
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexUnavailable
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search.support import World, lines

pytestmark = pytest.mark.anyio

ANSWERS: Final[dict[str, dict[str, Any]]] = {"false": {"acknowledged": False}, "no key": {}}
EACH = pytest.mark.parametrize("answer", ANSWERS)


@pytest.mark.parametrize("body", [b'{"acknowledged":"true"}', b'{"acknowledged":1}', b"[]", b"x"])
async def test_only_true_is_an_acknowledgement(body: bytes) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    client = OpenSearchClient(Settings(), transport)
    try:
        with pytest.raises(IndexUnavailable):
            await client.put_alias("new", "alias")
    finally:
        await client.aclose()


class Unacknowledged(r.Hooked):
    """The real node, but its answer to the first alias request that ``wanted`` takes is scripted;
    with ``carried_out`` the node is sent that request all the same."""

    def __init__(self, answer: str, carried_out: bool, *, deletion: bool = False) -> None:
        self.answered = 0

        async def before(request: httpx.Request) -> httpx.Response | None:
            aliases = request.method == "POST" and request.url.path == "/_aliases"
            if not aliases or (b"remove_index" in request.content) is not deletion:
                return None
            if self.answered:
                return None
            self.answered += 1
            if carried_out:
                done = await self.inner.handle_async_request(request)
                await done.aread()
                assert done.status_code == 200
            return httpx.Response(200, json=ANSWERS[answer])

        super().__init__(before)


async def filled(world: World) -> UUID:
    source = await world.source()
    await world.add(source, "a", lines("needle words"))
    return source


async def found(world: World, source: UUID) -> int:
    return len((await q.find(world, "needle", source)).hits)


@pytest.mark.parametrize("carried_out", [True, False])
@EACH
async def test_the_first_alias(world: World, answer: str, carried_out: bool) -> None:
    source = await filled(world)
    transport = Unacknowledged(answer, carried_out)

    with pytest.raises(IndexUnavailable):
        await world.run(source, transport=transport)

    assert transport.answered == 1
    (made,) = await world.indexes()  # not deleted: the alias can still come to it
    assert await world.entries() == {}
    await world.run(source)
    assert await found(world, source) == 1
    if carried_out:
        assert await world.index() == made


@pytest.mark.parametrize("moved", [True, False])
@EACH
async def test_the_switch_of_a_rebuild(world: World, answer: str, moved: bool) -> None:
    """Mutation: the key not looked at."""
    source = await filled(world)
    await world.run(source)
    old, documents = await world.index(), await world.documents()
    transport = Unacknowledged(answer, moved)

    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, transport)

    assert transport.answered == 1
    live = await world.index()
    assert (live != old) is moved
    if moved:  # the deletion of the new index is refused: the alias has left the old one
        assert await world.indexes() == sorted([old, live])
    else:
        assert await world.indexes() == [old]
    assert await world.documents() == documents
    assert await found(world, source) == 1


@pytest.mark.parametrize("carried_out", [True, False])
@EACH
async def test_the_deletion_beside_a_live_index(
    world: World, answer: str, carried_out: bool
) -> None:
    source = await filled(world)
    await world.run(source)
    live = await world.index()
    left = f"{mapping.index_name(world.alias, None)}-g20000101000000000000"
    await q.create(world, left)
    transport = Unacknowledged(answer, carried_out, deletion=True)
    client = OpenSearchClient(world.settings, transport)

    try:
        async with world.connect() as conn:
            with pytest.raises(IndexUnavailable):
                await index_purge.purge_replaced(world.env, conn, client)
    finally:
        await client.aclose()

    assert transport.answered == 1
    assert await world.index() == live
    assert await world.indexes() == ([live] if carried_out else sorted([left, live]))
    assert await found(world, source) == 1


async def test_a_first_rebuild_that_gets_no_answer_before_its_switch(world: World) -> None:
    """No alias, and no switch was sent: the new index is deleted. Mutation: what the alias named
    before the build taken for what a switch asked for."""

    async def before(request: httpx.Request) -> None:
        if request.url.path.endswith("/_refresh"):
            raise httpx.ConnectError("synthetic", request=request)

    transport = r.Hooked(before)
    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, transport)

    assert "POST /_aliases" not in transport.requests
    assert [request for request in transport.requests if request.startswith("DELETE /")]
    assert await world.indexes() == []
