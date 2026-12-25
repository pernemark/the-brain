"""The index as a whole, when whoever cleans up, creates or switches it has lost its session and
with it the lock (M12-76): no live index is deleted, and the alias stands on one index.

The first holder waits before one of its requests, its session is ended, the second does its work,
and then the first goes on. Real PostgreSQL and OpenSearch, synthetic data.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Final
from uuid import UUID

import httpx
import pytest

from brain.search import chunks_calc, index_purge
from brain.search import index_locks as locks
from brain.search import index_mapping_policy as mapping
from brain.search.index_rebuild import RebuildReport
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexRejected, IndexUnavailable
from tests.core.lost_lock_support import Gate
from tests.search import late_support as late
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search.support import World, lines

pytestmark = pytest.mark.anyio

Wanted = Callable[[httpx.Request], bool]
Step = Callable[[], Awaitable[None]]
GRACE: Final = 60


def sets_alias(request: httpx.Request) -> bool:
    """The request that gives an index the alias, a first one or a switch."""
    alias = request.method != "GET" and "_alias" in request.url.path
    return alias and not deletes(request)


def reads_alias(request: httpx.Request) -> bool:
    return request.method == "GET" and "/_alias/" in request.url.path


def lists_indexes(request: httpx.Request) -> bool:
    return request.method == "GET" and request.url.path.endswith("*/_alias")


def deletes(request: httpx.Request) -> bool:
    """The request that deletes an index, also one that does it beside the live one."""
    return request.method == "DELETE" or b"remove_index" in request.content


async def purge(world: World, transport: httpx.AsyncBaseTransport) -> int:
    """The document index's part of a purge that deletes what a killed rebuild left."""
    client = OpenSearchClient(world.settings, transport)
    try:
        async with world.connect() as conn:
            return await index_purge.purge_replaced(world.env, conn, client)
    finally:
        await client.aclose()


async def clean_up(world: World, kind: str, transport: httpx.AsyncBaseTransport) -> Any:
    if kind == "purge":
        return await purge(world, transport)
    return await r.rebuild(world, None, transport)


async def nothing(request: httpx.Request) -> None:
    del request


async def filled(world: World) -> UUID:
    """A source with one item that a search finds."""
    source = await world.source()
    await world.add(source, "a", lines("needle words"))
    return source


async def leave(world: World, number: int = 0) -> str:
    """An index of a killed rebuild, older than every other."""
    name = f"{mapping.index_name(world.alias, None)}-g2000010100000000000{number}"
    await q.create(world, name)
    return name


async def found(world: World, source: UUID, word: str = "needle") -> int:
    return len((await q.find(world, word, source)).hits)


async def write_marks(world: World) -> dict[str, Any]:
    """The indexes the alias names, each with its ``is_write_index``."""
    answer = (await world.call("GET", f"/_alias/{world.alias}")).json()
    return {
        name: held["aliases"][world.alias].get("is_write_index") for name, held in answer.items()
    }


# --- a late clean-up (criterion 1) ----------------------------------------------------------------


@pytest.mark.parametrize("held_at", [reads_alias, lists_indexes, deletes])
@pytest.mark.parametrize("kind", ["purge", "rebuild"])
async def test_a_late_clean_up_deletes_no_live_index(
    world: World, kind: str, held_at: Wanted
) -> None:
    """Mutations: the statement on the lock's connection left out; made before the two reads."""
    source = await filled(world)
    await world.run(source)
    await leave(world)
    held = late.Held(held_at)
    first = clean_up(world, kind, held)
    async with late.lost(world, locks.REBUILD_LOCK, first, held.gate) as task:
        second = await r.rebuild(world)
        right = await world.documents()
        assert len(right) == 1
    assert await world.index() == second.index
    assert await world.indexes() == [second.index]
    assert await world.documents() == right
    assert await found(world, source) == 1
    assert (await r.check(world)).state == "ok"
    # The late deletion itself is refused: the alias has moved on.
    assert late.ended_as(task) == ("IndexRejected" if held_at is deletes else "AdminShutdown")


@pytest.mark.parametrize("deleted", ["after the switch", "while it is filled"])
@pytest.mark.parametrize("kind", ["purge", "rebuild"])
async def test_an_index_that_goes_live_during_a_late_clean_up_stands(
    world: World, kind: str, deleted: str
) -> None:
    """The clean-up lists the index that a second rebuild still fills. Without the statement on the
    lock's connection it would delete it, before or after that one switches."""
    source = await filled(world)
    await world.run(source)
    listing, switched = Gate(), asyncio.Event()

    async def before(request: httpx.Request) -> None:
        if lists_indexes(request):
            await listing()
        elif deletes(request) and deleted == "after the switch":
            await switched.wait()

    filling = late.Held()
    first = clean_up(world, kind, r.Hooked(before))
    async with late.lost(world, locks.REBUILD_LOCK, first, listing) as task:
        rebuilding = asyncio.create_task(r.rebuild(world, None, filling))
        await filling.gate.reached.wait()
        leftover = await leave(world)  # what the clean-up has to delete, had it the lock
        assert len(await world.indexes()) == 3
        listing.release()
        await asyncio.wait({task}, timeout=2)  # it has read the list; without a repair it waits
        filling.gate.release()
        second = await rebuilding
        right = await world.documents()
        switched.set()
    assert await world.index() == second.index
    assert await world.documents() == right
    assert await found(world, source) == 1
    assert late.ended_as(task) == "AdminShutdown"
    assert set(await world.indexes()) <= {second.index, leftover}
    assert (await r.rebuild(world)).documents == 1  # the next clean-up
    assert len(await world.indexes()) == 1


# --- a late switch while the clean-up has the lock (criterion 1, amendment 2 of 2026-12-25) -------


@pytest.mark.parametrize("nth", [1, 2])
@pytest.mark.parametrize("kind", ["purge", "rebuild"])
async def test_a_late_switch_during_a_clean_up_keeps_its_index(
    world: World, kind: str, nth: int
) -> None:
    """The index of a rebuild that lost the lock is on the list of a clean-up that has it, and the
    switch to it arrives before the clean-up's first or second deletion.
    Mutations: a plain ``DELETE``; ``must_exist`` left out."""
    source = await filled(world)
    await world.run(source)
    right = await world.documents()
    held = held_switch("request")
    seen: list[str] = []

    async def before(request: httpx.Request) -> None:
        if deletes(request) and not task.done():
            seen.append(request.method)
            if len(seen) == nth:
                held.gate.release()
                await asyncio.wait({task})

    first = r.rebuild(world, None, held)
    async with late.lost(world, locks.REBUILD_LOCK, first, held.gate) as task:
        leftover = await leave(world)
        (new,) = {*await world.indexes()} - {leftover, await world.index()}
        with pytest.raises(IndexRejected):
            await clean_up(world, kind, r.Hooked(before))
        assert late.ended_as(task) == "AdminShutdown"
    assert await world.index() == new
    assert (leftover in await world.indexes()) is (nth == 1)
    assert await world.documents() == right
    assert await found(world, source) == 1
    assert (await r.check(world)).state == "ok"
    await clean_up(world, kind, r.Hooked(nothing))
    assert await world.indexes() == [await world.index()]
    assert await world.documents() == right


async def test_a_switch_that_comes_after_the_deletion_of_its_index_is_refused(world: World) -> None:
    source = await filled(world)
    await world.run(source)
    old, right = await world.index(), await world.documents()
    held = held_switch("request")
    first = r.rebuild(world, None, held)
    async with late.lost(world, locks.REBUILD_LOCK, first, held.gate) as task:
        assert await purge(world, r.Hooked(nothing)) == 1
    assert late.ended_as(task) == "IndexRejected"
    assert await write_marks(world) == {old: True}
    assert await world.indexes() == [old]
    assert await world.documents() == right
    assert await found(world, source) == 1


@pytest.mark.parametrize("names", [1, 2])
@pytest.mark.parametrize("kind", ["purge", "rebuild"])
async def test_an_alias_of_before_is_cleaned_up_beside(world: World, kind: str, names: int) -> None:
    """The alias of an installation of today has no mark, and may stand on two indexes."""
    source = await filled(world)
    await world.run(source)
    live = [await world.index()]
    if names == 2:
        live.append(await leave(world, 1))
    leftover = await leave(world, 2)
    await q.point(world, *live)
    if kind == "purge":
        assert await purge(world, r.Hooked(nothing)) == 1
        assert await write_marks(world) == dict.fromkeys(live, True if names == 1 else None)
        assert await world.indexes() == sorted(live)
    else:
        report = await r.rebuild(world)
        assert report.replaced == tuple(sorted(live))
        assert await world.indexes() == [report.index]
        assert await found(world, source) == 1
    assert leftover not in await world.indexes()


async def test_a_search_finds_its_documents_while_leftovers_are_deleted(world: World) -> None:
    """Mutation: the alias taken from the live index and not given back."""
    source = await filled(world)
    await world.run(source)
    await world.refresh()
    for number in range(5):
        await leave(world, number)
    totals: list[int] = []

    async def look() -> None:
        answer = await world.call("POST", f"/{world.alias}/_search", {"query": {"match_all": {}}})
        totals.append(answer.json()["hits"]["total"]["value"] if answer.is_success else 0)
        totals.append(await found(world, source))

    async def before(request: httpx.Request) -> None:
        if deletes(request):
            await look()

    cleaning = asyncio.create_task(purge(world, r.Hooked(before)))
    while not cleaning.done():  # beside the deletions too, as often as it comes
        await look()
    assert await cleaning == 5
    await look()
    assert len(totals) >= 12  # two before each deletion and two after the last
    assert set(totals) == {1}


@pytest.mark.parametrize("gone", ["leftover", "live"])
async def test_an_index_that_is_gone_before_its_deletion(world: World, gone: str) -> None:
    source = await filled(world)
    await world.run(source)
    live, leftovers = await world.index(), [await leave(world, number) for number in (0, 1)]
    done: list[str] = []

    async def before(request: httpx.Request) -> None:
        if deletes(request) and not done:
            done.append(leftovers[0] if gone == "leftover" else live)
            await world.call("DELETE", f"/{done[0]}")

    if gone == "leftover":
        assert await purge(world, r.Hooked(before)) == 2
        assert await write_marks(world) == {live: True}
        assert await world.indexes() == [live]
    else:
        with pytest.raises(IndexRejected):
            await purge(world, r.Hooked(before))
        assert await world.indexes() == leftovers


# --- two first jobs (criterion 2) -----------------------------------------------------------------


async def test_a_late_first_job_makes_no_second_alias(world: World) -> None:
    """Mutations: ``is_write_index`` left out; the own index kept after the refusal."""
    one, two = await filled(world), await filled(world)
    held = late.Held(sets_alias)
    async with late.lost(world, locks.CREATE_LOCK, world.run(one, None, held), held.gate) as task:
        await world.run(two)
        index = await world.index()
    assert late.ended_as(task) == "IndexRejected"
    assert await write_marks(world) == {index: True}
    assert await world.indexes() == [index]
    for source in (one, two):
        await world.run(source)
        assert await found(world, source) == 1
    assert (await r.check(world)).state == "ok"


UNKNOWN: Final = [
    httpx.Response(503, json={"error": {"type": "cluster_block_exception"}, "status": 503}),
    httpx.Response(500, json={"error": {"type": "process_cluster_event_timeout_exception"}}),
    httpx.Response(500, json={"error": "illegal_state_exception"}),
    httpx.Response(500, content=b"illegal_state_exception"),
    httpx.Response(502, json={"error": {"type": "illegal_state_exception"}, "status": 502}),
]


@pytest.mark.parametrize("answer", UNKNOWN)
async def test_an_unknown_answer_to_the_first_alias_deletes_nothing(
    world: World, answer: httpx.Response
) -> None:
    """It was carried out, for all the job knows. Mutation: every 5xx taken for a refusal."""
    source = await filled(world)
    real = httpx.AsyncHTTPTransport()

    async def carried_out(request: httpx.Request) -> httpx.Response | None:
        if not sets_alias(request):
            return None
        await (await real.handle_async_request(request)).aread()
        return httpx.Response(answer.status_code, content=answer.content)

    transport = r.Hooked(carried_out)
    with pytest.raises(IndexUnavailable):
        await world.run(source, None, transport)
    await real.aclose()
    assert not any(request.startswith("DELETE") for request in transport.requests)
    index = await world.index()
    await world.run(source)
    assert await world.indexes() == [index]
    assert await found(world, source) == 1


# --- a late switch (criterion 3) ------------------------------------------------------------------


def switch_read(held: Callable[[], late.Held]) -> Wanted:
    """The read of the alias right before the switch, once the new index is counted."""

    def wanted(request: httpx.Request) -> bool:
        return reads_alias(request) and any(seen.endswith("/_count") for seen in held().requests)

    return wanted


def held_switch(at: str) -> late.Held:
    """The transport of a rebuild that waits before its switch, or before the read for it."""
    held = late.Held(sets_alias if at == "request" else switch_read(lambda: held))
    return held


@pytest.mark.parametrize("marked", [True, False], ids=["marked", "of today"])
@pytest.mark.parametrize("old_is", ["there", "gone"])
@pytest.mark.parametrize("at", ["read", "request"])
async def test_a_late_switch_leaves_the_alias_to_the_second(
    world: World, at: str, old_is: str, marked: bool
) -> None:
    """Mutations: ``must_exist`` and ``is_write_index`` both left out; the statement left out."""
    source = await filled(world)
    await world.run(source)
    old = await world.index()
    if not marked:
        await q.point(world, old)
    held = held_switch(at)
    first = r.rebuild(world, None, held)
    async with late.lost(world, locks.REBUILD_LOCK, first, held.gate) as task:

        async def in_the_grace(seconds: float) -> None:
            """The second has switched, and the old index is still there."""
            held.gate.release()
            await asyncio.wait({task})

        second = await (
            r.rebuild(world, grace=GRACE, sleep=in_the_grace)
            if old_is == "there"
            else r.rebuild(world)
        )
    assert list(marks := await write_marks(world)) == [second.index]
    assert await world.indexes() == [second.index]
    assert marks == {second.index: True}
    assert late.ended_as(task) == ("AdminShutdown" if at == "read" else "IndexRejected")
    assert await found(world, source) == 1
    assert (await r.check(world)).state == "ok"


async def test_an_alias_of_today_is_switched_as_before(world: World) -> None:
    source = await filled(world)
    await world.run(source)
    old = await world.index()
    await q.point(world, old)
    assert await write_marks(world) == {old: None}
    report = await r.rebuild(world)
    assert report.replaced == (old,)
    assert await write_marks(world) == {report.index: True}
    assert await world.indexes() == [report.index]


async def test_a_late_first_switch_leaves_the_alias_to_a_first_job(world: World) -> None:
    """There was no alias when the rebuild began. Mutation: ``is_write_index`` left out of the
    switch."""
    source = await filled(world)
    held = held_switch("request")
    first = r.rebuild(world, None, held)
    async with late.lost(world, locks.REBUILD_LOCK, first, held.gate) as task:
        await world.run(source)
        index = await world.index()
        right = await world.documents()
    assert list(marks := await write_marks(world)) == [index]
    assert await world.indexes() == [index]
    assert marks == {index: True}
    assert await world.documents() == right
    assert late.ended_as(task) == "IndexRejected"
    assert await found(world, source) == 1


async def test_a_rebuild_takes_the_alias_from_a_late_first_job(world: World) -> None:
    """The rebuild has the lock. An index job that lost it makes an index and gives it the alias
    while the rebuild fills its own. Mutation: the switch takes the alias from the indexes that had
    it when the rebuild began."""
    source = await filled(world)
    named: list[str] = []
    held = late.Held(lambda request: request.method == "PUT")
    async with late.lost(world, locks.CREATE_LOCK, world.run(source, None, held), held.gate) as job:

        async def before(request: httpx.Request) -> None:
            if late.is_bulk(request) and not job.done():
                held.gate.release()
                await asyncio.wait({job})
                named.append(await world.index())

        report = await r.rebuild(world, None, r.Hooked(before))
    # It learns of the loss when it gives the create lock back, and has no connection after that.
    assert late.ended_as(job) == "OperationalError"
    assert len(named) == 1
    assert named != [report.index]
    assert await write_marks(world) == {report.index: True}
    assert await found(world, source) == 1
    assert (await r.check(world)).state == "ok"


# --- a switch without an answer (amendment 3 of 2026-12-25) ---------------------------------------


class Unanswered(r.Hooked):
    """The real transport, but the switch gets no answer, and is carried out when the test says so.
    ``meanwhile`` runs when it is sent, ``deleting`` before the deletion of the new index."""

    def __init__(self, meanwhile: Step, deleting: Step) -> None:
        self.sent_switch: httpx.Request | None = None

        async def before(request: httpx.Request) -> None:
            if sets_alias(request) and self.sent_switch is None:
                self.sent_switch = request
                await meanwhile()
                raise httpx.ReadTimeout("synthetic")
            if deletes(request) and self.sent_switch is not None:
                await deleting()

        super().__init__(before)

    async def arrive(self) -> int:
        """The switch is carried out now, or refused; its status."""
        assert self.sent_switch is not None
        async with httpx.AsyncHTTPTransport() as real:
            answer = await real.handle_async_request(self.sent_switch)
            await answer.aread()
        return answer.status_code


async def no_step() -> None:
    pass


async def cut_short(world: World, monkeypatch: pytest.MonkeyPatch) -> tuple[UUID, str, Step]:
    """A source with a text of three chunks, its index, and the step that withdraws two of them."""
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 10)
    source = await filled(world)
    cut = await world.add(source, "cut", lines("shared", "withdrawn", "withdrawn"))
    await world.run(source)

    async def withdraw() -> None:
        await late.set_text(world, cut, "shared")

    return source, await world.index(), withdraw


async def whole(world: World, source: UUID) -> None:
    bodies = {d["body"].strip() for d in (await world.documents()).values()}
    assert bodies == {"needle", "words", "shared"}
    assert await found(world, source, "withdrawn") == 0
    assert await found(world, source, "shared") == 1
    assert (await r.check(world)).state == "ok"


async def test_a_switch_that_arrives_after_its_index_is_gone_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: the index of a switch without an answer is left there."""
    source, old, withdraw = await cut_short(world, monkeypatch)
    transport = Unanswered(withdraw, no_step)
    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, transport)
    assert await transport.arrive() == 404
    assert await write_marks(world) == {old: True}
    assert await world.indexes() == [old]
    await whole(world, source)


async def test_a_switch_that_arrives_before_the_deletion_keeps_its_index(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: a plain ``DELETE`` in place of the request that names the old index."""
    source, old, withdraw = await cut_short(world, monkeypatch)
    live: list[str] = []

    async def arrives() -> None:
        assert await transport.arrive() == 200
        live.append(await world.index())

    transport = Unanswered(withdraw, arrives)
    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, transport)
    (new,) = live
    assert await write_marks(world) == {new: True}
    assert await world.indexes() == sorted([old, new])
    await whole(world, source)


@pytest.mark.parametrize("then", ["index job", "rebuild"])
async def test_a_switch_and_a_deletion_without_an_answer(
    world: World, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """What is left, and accepted: the index stays, and the switch arrives after the catch-up."""
    source, old, withdraw = await cut_short(world, monkeypatch)

    async def no_answer() -> None:
        raise httpx.ReadTimeout("synthetic")

    transport = Unanswered(withdraw, no_answer)
    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, transport)
    assert await world.index() == old
    await whole(world, source)
    assert await transport.arrive() == 200
    assert await world.index() != old
    assert await found(world, source, "withdrawn") == 1
    if then == "rebuild":
        await r.rebuild(world)
    else:
        await world.run(source)
    await whole(world, source)


async def test_a_first_switch_without_an_answer_leaves_its_index(world: World) -> None:
    """The alias named nothing. The catch-up makes a first index, and the switch comes too late."""
    source = await filled(world)
    transport = Unanswered(no_step, no_step)
    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, transport)
    assert not any(request.startswith("DELETE") for request in transport.requests)
    assert len(await world.indexes()) == 2
    first = await world.index()
    assert await transport.arrive() == 500
    assert await write_marks(world) == {first: True}
    assert await found(world, source) == 1
    report: RebuildReport = await r.rebuild(world)
    assert await world.indexes() == [report.index]


# --- a full disk (amendment 3) --------------------------------------------------------------------


async def block(world: World, index: str, on: bool | None) -> None:
    """What OpenSearch does to an index when its disk is nearly full."""
    settings = {"index.blocks.read_only_allow_delete": on}
    assert (await world.call("PUT", f"/{index}/_settings", settings)).status_code == 200


async def test_a_blocked_live_index_keeps_its_leftover(world: World) -> None:
    source = await filled(world)
    await world.run(source)
    live, right = await world.index(), await world.documents()
    leftover = await leave(world)
    await block(world, live, True)
    with pytest.raises(IndexRejected):
        await purge(world, r.Hooked(nothing))
    assert await write_marks(world) == {live: True}
    assert await world.indexes() == [leftover, live]
    assert await world.documents() == right
    assert await found(world, source) == 1
    await block(world, live, None)
    assert await purge(world, r.Hooked(nothing)) == 1
    assert await world.indexes() == [live]


async def test_a_switch_without_an_answer_beside_a_blocked_index(world: World) -> None:
    source = await filled(world)
    await world.run(source)
    live = await world.index()

    async def blocked() -> None:
        await block(world, live, True)

    with pytest.raises(IndexUnavailable):
        await r.rebuild(world, None, Unanswered(blocked, no_step))
    assert await world.index() == live
    assert len(await world.indexes()) == 2
    assert await found(world, source) == 1


# --- what a late switch leaves in the new index (criterion 4) ------------------------------------


@pytest.mark.parametrize("process", ["goes on", "is gone"])
async def test_what_a_late_switch_leaves_goes_with_an_index_job(
    world: World, monkeypatch: pytest.MonkeyPatch, process: str
) -> None:
    """An index job works on the old index between the last statement of a rebuild and its switch.
    Mutation: the count at the end of the index job left out (M12-75)."""
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 10)
    source = await filled(world)
    await world.add(source, "deleted", lines("deletedword"))
    cut = await world.add(source, "cut", lines("shared", "withdrawn", "withdrawn"))
    await world.run(source)
    old = await world.index()

    def wanted(request: httpx.Request) -> bool:
        if process == "is gone" and "POST /_aliases" in held.requests[:-1]:
            raise asyncio.CancelledError  # nothing of the process goes on after its switch
        return sets_alias(request)

    held = late.Held(wanted)
    first = r.rebuild(world, None, held)
    async with late.lost(world, locks.REBUILD_LOCK, first, held.gate) as task:
        await world.delete(source, "deleted")
        await world.add(source, "new", lines("newword"))
        await late.set_text(world, cut, "shared")
        await world.run(source)
        assert await world.index() == old
        right = await world.documents()
        assert await found(world, source, "withdrawn") == 0
    new = await world.index()
    assert new != old
    if process == "is gone":
        assert task.cancelled()
        assert await found(world, source, "withdrawn") == 1
        await world.run(source)
    else:
        assert late.ended_as(task) == "AdminShutdown"
    assert await world.documents(new) == right
    assert await found(world, source, "withdrawn") == 0
    assert await found(world, source, "deletedword") == 0
    assert await found(world, source, "newword") == 1
    assert (await r.check(world)).state == "ok"
