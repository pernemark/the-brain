"""What no version refuses, because none stands there, goes with the source's next index job
(M12-75 criterion 2): chunks past the present count, an item deleted before it had an entry, and a
write that comes after OpenSearch has forgotten the deletion.

The first job runs in a worker that is suspended: its lease ends, and the queue gives the job to
another worker. Real PostgreSQL and OpenSearch, synthetic data.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.core import jobs, worker
from brain.core.job_types import Job
from brain.search import chunks_calc, index_job
from brain.search.opensearch_client import OpenSearchClient
from tests.search import late_support as late
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search.support import World, job, lines

pytestmark = pytest.mark.anyio

ITEM = "item"


async def _suspended(seconds: float) -> None:
    """A worker whose heartbeat never beats."""
    del seconds
    await asyncio.Event().wait()


async def one_job(
    world: World,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    ahead: timedelta = timedelta(),
    errors: list[str] | None = None,
) -> None:
    """A worker, its clock ``ahead``, that takes one ``index`` job from the queue and ends."""
    client = OpenSearchClient(world.settings, transport)
    handler = index_job.build_handler(world.env, None, client)
    stop = asyncio.Event()

    async def handled(found: Job) -> None:
        stop.set()
        try:
            await handler(found)
        except Exception as error:
            if errors is not None:
                errors.append(type(error).__name__)
            raise

    try:
        await worker.run(
            world.connect,
            {"index": handled},
            stop,
            kinds=["index"],
            poll_seconds=0.05,
            clock=lambda: datetime.now(UTC) + ahead,
            sleep=_suspended,
        )
    finally:
        await client.aclose()


async def forgotten(world: World) -> None:
    """Return once OpenSearch has forgotten every deletion made before this call. A probe that is
    deleted now is forgotten after them; then an older version of it is accepted."""
    index = await world.index()
    settings = {"index.gc_deletes": "1ms"}
    assert (await world.call("PUT", f"/{index}/_settings", settings)).status_code == 200
    path = f"/{index}/_doc/probe-{uuid4().hex}?version_type=external&version="
    document = {"asset_id": str(uuid4()), "chunk": 0}
    assert (await world.call("PUT", f"{path}5", document)).status_code == 201
    assert (await world.call("DELETE", f"{path}6")).status_code == 200
    while (answer := await world.call("PUT", f"{path}4", document)).status_code == 409:
        await asyncio.sleep(0.05)
        await world.refresh()
    assert answer.status_code == 201
    assert (await world.call("DELETE", f"{path}7")).status_code == 200


async def _shorter(world: World, source: UUID, asset: UUID) -> None:
    """The older text has more chunks than the one after it, of the same revision."""
    await late.set_text(world, asset, "shared")


async def _deleted(world: World, source: UUID, asset: UUID) -> None:
    await world.delete(source, ITEM)


Then = Callable[[World, UUID, UUID], Awaitable[None]]
CASES: dict[str, tuple[bool, Then, bool]] = {
    # whether the item has an entry, what happens meanwhile, whether the deletion is forgotten
    "chunks past the count": (True, _shorter, False),
    "no entry yet": (False, _deleted, False),
    "the deletion is forgotten": (True, _deleted, True),
}


async def the_late_call(
    world: World, source: UUID, name: str, *, during: bool = False
) -> tuple[dict[str, Any], str]:
    """The first job, its repetition through the queue and the late call, whose documents are in
    the index afterwards, but with ``during``: then it comes before the repetition ends. What the
    index has to hold, and the error of the first job."""
    known, meanwhile, forget = CASES[name]
    asset = await world.add(source, ITEM, lines("shared"))
    if known:
        await world.run(source)
    await late.set_text(world, asset, "shared", "firstword", "firstword")
    async with world.connect() as conn:
        queued = await jobs.enqueue(conn, "index", job(source).payload, uuid4().hex)
    held = late.Held()
    errors: list[str] = []
    first = one_job(world, held, errors=errors)
    async with late.lost(world, source, first, held.gate) as task:

        async def before(request: httpx.Request) -> None:
            if during and not task.done():
                held.gate.release()
                await asyncio.wait({task})

        await meanwhile(world, source, asset)
        await one_job(world, r.Hooked(before), ahead=timedelta(hours=1))
        done = await world.rows("SELECT state, attempts FROM jobs WHERE id = %s", queued)
        assert done == [("succeeded", 2)]
        right = await world.documents()
        if forget and not during:
            await forgotten(world)
    if not during:
        assert set(await world.documents()) > set(right), "some of the late call is accepted"
    (error,) = errors
    if during:
        return {id_: doc for id_, doc in right.items() if doc["body"] != "firstword"}, error
    return right, error


@pytest.fixture(autouse=True)
def short_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 10)


@pytest.mark.parametrize("name", CASES)
async def test_the_next_index_job_takes_what_a_late_call_left(world: World, name: str) -> None:
    """Mutations: no count at the end of the job; the count in a repetition alone."""
    source = await world.source()
    await world.add(source, "beside", lines("beside"))
    await world.run(source)
    right, error = await the_late_call(world, source, name)
    found = (await q.find(world, "firstword", source)).hits
    assert len(found) == (1 if name == "chunks past the count" else 0)
    await world.run(source)
    assert await world.documents() == right
    assert (await q.find(world, "firstword", source)).hits == ()
    assert (await r.check(world)).state == "ok"
    assert error == ("IndexOvertaken" if name == "chunks past the count" else "AdminShutdown")


@pytest.mark.parametrize("name", ["chunks past the count", "no entry yet"])
async def test_the_repetition_takes_what_came_before_its_end(world: World, name: str) -> None:
    source = await world.source()
    await world.add(source, "beside", lines("beside"))
    await world.run(source)
    right, error = await the_late_call(world, source, name, during=True)
    assert await world.documents() == right
    assert (await q.find(world, "firstword", source)).hits == ()
    assert (await r.check(world)).state == "ok"
    await world.run(source)
    assert await world.documents() == right
    assert error == "AdminShutdown"  # it was the first to write


async def test_missing_documents_do_not_hide_what_a_late_call_left(world: World) -> None:
    """Mutation: sweep only when there are more documents than the entries count."""
    source = await world.source()
    missing = [await world.add(source, f"beside-{n}", lines("beside")) for n in range(5)]
    await world.run(source)
    right, _ = await the_late_call(world, source, "chunks past the count")
    index = await world.index()
    for asset in missing:
        answer = await world.call("DELETE", f"/{index}/_doc/{asset}:0")
        assert answer.status_code == 200
        del right[f"{asset}:0"]
    assert len((await q.find(world, "firstword", source)).hits) == 1
    await world.run(source)
    assert await world.documents() == right
    assert (await q.find(world, "firstword", source)).hits == ()
    assert (await r.check(world)).state == "count"
