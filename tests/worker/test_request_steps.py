"""What the worker carries out for an operator (M13-21 criteria 1, 3, 4, 7 and 9). Real PostgreSQL
and OpenSearch, synthetic data only.

Mutations: the switch of the source not looked at; ``may_act`` taken as yes when it could not be
asked; the text of an exception in the report; a connection that keeps its lock."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core import db, operator_request_process
from brain.core.operator_request_policy import ACTIONS, WORKER
from brain.core.operator_request_process import Own
from brain.search import index_job, index_locks, index_rebuild, reindex_job
from brain.search.opensearch_client import OpenSearchClient
from brain.worker import rebuild_index, request_steps
from tests.core.operator_request_support import ASKER, PERSON
from tests.worker.request_support import (
    CHECK,
    REBUILD,
    REINDEX,
    Holding,
    Site,
    report,
)

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-TEXT"
LOCKS = (
    "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
    "WHERE l.locktype = 'advisory' AND d.datname = current_database()"
)


@pytest.fixture
async def site(own_database_url: str, tmp_path: Path) -> AsyncIterator[Site]:
    made = Site(own_database_url, tmp_path)
    await made.identities()
    try:
        yield made
    finally:
        await made.world.drop_indexes()


def test_every_action_of_the_worker_is_here() -> None:
    of_the_worker = {name for name, action in ACTIONS.items() if action.performer == WORKER}
    assert set(request_steps.ACTIONS) == of_the_worker


# --- criterion 1 ----------------------------------------------------------------------------------


async def test_check_index_says_what_the_command_says(site: Site) -> None:
    world = site.world
    (found,) = await site.carried(await site.ask(CHECK))
    nothing = {"index": None, "documents": 0, "indexed": 0, "pending": 0}
    assert (found.state, report(found)) == (
        "done",
        ("done", None, {"state": "no_index", **nothing}),
    )

    source = await site.indexed_source()
    index = await world.index()
    (found,) = await site.carried(await site.ask(CHECK))
    good = {"state": "ok", "index": index, "documents": 2, "indexed": 2, "pending": 0}
    assert report(found) == ("done", None, good)

    await world.add(source, "three", link=None)
    (found,) = await site.carried(await site.ask(CHECK))
    assert report(found)[2] == {**good, "state": "pending", "documents": 0, "indexed": 0} | {
        "pending": 1
    }

    await world.run(source)
    (document, *_) = await world.documents()
    await world.call("DELETE", f"/{index}/_doc/{document}")
    await world.refresh()
    (found,) = await site.carried(await site.ask(CHECK))
    assert report(found)[2] == {**good, "state": "count", "documents": 3}

    await world.call("PUT", f"/{world.alias}-other")
    moved = [
        {"remove": {"index": index, "alias": world.alias}},
        {"add": {"index": f"{world.alias}-other", "alias": world.alias}},
    ]
    await world.call("POST", "/_aliases", {"actions": moved})
    (found,) = await site.carried(await site.ask(CHECK))
    assert (found.state, report(found)[2]["state"]) == ("done", "stale")


async def test_rebuild_index_has_the_numbers_of_the_command(site: Site) -> None:
    await site.indexed_source()
    old = await site.world.index()
    (found,) = await site.carried(await site.ask(REBUILD))
    new = await site.world.index()
    assert new != old
    assert await site.world.indexes() == [new]
    numbers = {"sources": 1, "items": 2, "documents": 2, "catch_up_failed": 0}
    assert (found.state, report(found)) == (
        "done",
        ("done", None, {"index": new, "replaced": 1, **numbers}),
    )


@pytest.mark.parametrize(("asked", "grace"), [(None, 8.0), (0, 0), (7, 7)])
async def test_the_waits_mean_what_the_options_of_the_command_mean(
    site: Site, monkeypatch: pytest.MonkeyPatch, asked: int | None, grace: float
) -> None:
    given: dict[str, Any] = {}

    async def rebuild(*parts: object, **waits: object) -> index_rebuild.RebuildReport:
        given.update(waits)
        return index_rebuild.RebuildReport("x", (), 0, 0, 0)

    monkeypatch.setattr(index_rebuild, "rebuild", rebuild)
    number = await site.ask({**REBUILD, "lock_wait_seconds": 9, "grace_seconds": asked})
    async with site.loop(search_timeout_seconds=2):
        await site.ended(number)
    assert given == {"lock_wait": 9, "grace": grace}


async def test_reindex_queues_the_job_and_does_not_wait(site: Site) -> None:
    source = await site.indexed_source()
    (found,) = await site.carried(await site.ask(REINDEX, source))
    ((job, kind, state, payload),) = await site.world.rows(
        "SELECT id, kind, state, payload FROM jobs"
    )
    assert (found.state, report(found)) == ("done", ("done", None, {"job_id": str(job)}))
    assert (kind, state, payload["source_id"]) == (reindex_job.JOB_KIND, "queued", str(source))


# --- criterion 2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("channel", ["mcp", "console"])
async def test_what_no_person_confirmed_leaves_everything_as_it_was(
    site: Site, channel: str
) -> None:
    await site.indexed_source()
    entries = "SELECT e::text FROM search_index_entries e ORDER BY 1"
    before = await site.world.indexes(), await site.world.index(), await site.world.rows(entries)
    (found,) = await site.carried(await site.ask(REBUILD, channel=channel, needs_person=False))
    assert (found.failed_code, report(found)) == ("not_confirmed", ("not_started", None, None))
    after = await site.world.indexes(), await site.world.index(), await site.world.rows(entries)
    assert after == before


# --- criterion 3 ----------------------------------------------------------------------------------


async def disable(site: Site, name: str, how: str) -> None:
    statement = {
        "disabled": "UPDATE service_identities SET enabled = false WHERE name = %s",
        "gone": "DELETE FROM service_identities WHERE name = %s",
    }[how]
    await site.world.execute(statement, name)


@pytest.mark.parametrize("how", ["disabled", "gone"])
async def test_nothing_is_done_for_an_identity_that_is_off(site: Site, how: str) -> None:
    source = await site.indexed_source()
    old = await site.world.index()
    await disable(site, PERSON, how)
    confirmed = await site.ask(REBUILD)
    await disable(site, ASKER, how)
    asked = await site.ask(REINDEX, source)
    for found in await site.carried(confirmed, asked):
        assert (found.state, found.failed_code) == ("failed", "not_allowed")
        assert report(found) == ("not_started", None, None)
    assert await site.world.index() == old
    assert await site.world.rows("SELECT 1 FROM jobs") == []


async def test_a_confirmed_request_is_the_persons(site: Site) -> None:
    """Whoever asked for it may be off by now."""
    await site.indexed_source()
    await disable(site, ASKER, "disabled")
    (found,) = await site.carried(await site.ask(REBUILD))
    assert found.state == "done"


@pytest.mark.parametrize("where", ["waiting", "building"])
async def test_who_is_switched_off_during_a_rebuild_ends_it(
    site: Site, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """While it waits for the index jobs, and once it builds."""
    monkeypatch.setattr("brain.core.operator_request_loop.EXTEND_SECONDS", 0.05)
    monkeypatch.setattr("brain.core.operator_request_loop.EVERY_SECONDS", 0.05)
    await site.indexed_source()
    old = await site.world.index()
    held = asyncio.Event()
    if where == "building":
        monkeypatch.setattr(
            rebuild_index,
            "OpenSearchClient",
            lambda settings: OpenSearchClient(settings, Holding("before", held.set)),
        )
    waiting = LOCKS + " AND NOT l.granted"
    async with contextlib.AsyncExitStack() as stack, site.loop():
        if where == "waiting":
            holder = await stack.enter_async_context(site.world.connect())
            await stack.enter_async_context(index_locks.shared_index_lock(holder))
        number = await site.ask(REBUILD)
        async with asyncio.timeout(30):
            while where == "waiting" and await site.world.rows(waiting) == [(0,)]:
                await asyncio.sleep(0.02)
            if where == "building":
                await held.wait()
        await disable(site, PERSON, "disabled")
        found = await site.ended(number)
        assert (found.failed_code, report(found)) == (
            "not_allowed",
            ("unknown", "not_allowed", None),
        )
        assert await site.world.rows(waiting) == [(0,)]
        await stack.aclose()  # the index is free now, and the loop goes on
        assert (await site.ended(await site.ask(CHECK))).state == "done"
    assert await site.world.index() == old
    if where == "waiting":
        assert await site.world.indexes() == [old]


async def test_a_catalog_that_cannot_be_read_is_no_yes(site: Site) -> None:
    source = await site.indexed_source()
    number = await site.ask(REINDEX, source)
    await site.world.execute("ALTER TABLE service_identities RENAME TO away")
    (found,) = await site.carried(number)
    assert (found.failed_code, report(found)) == ("unavailable", ("not_started", None, None))
    assert await site.world.rows("SELECT 1 FROM jobs") == []


# --- criterion 4 ----------------------------------------------------------------------------------


async def test_a_source_that_is_off_or_removed(site: Site) -> None:
    off, removed = await site.world.source(enabled=False), await site.world.source()
    await site.remove(removed)
    numbers = [await site.ask(REINDEX, source) for source in (off, removed)]
    found = await site.carried(*numbers)
    assert [each.failed_code for each in found] == ["source_off", "removed"]
    assert [report(each) for each in found] == [
        ("failed", "source_off", None),
        ("failed", "removed", None),
    ]
    assert await site.world.rows("SELECT 1 FROM jobs") == []


async def test_busy_while_another_rebuild_has_the_index(site: Site) -> None:
    source = await site.indexed_source()
    world = site.world
    held = asyncio.Event()
    holding = Holding("before", held.set)
    client = OpenSearchClient(world.settings, holding)
    running = asyncio.create_task(
        index_rebuild.rebuild(world.env, None, client, lock_wait=60, grace=0)
    )
    try:
        await asyncio.wait_for(held.wait(), 60)
        numbers = [
            await site.ask(REBUILD),
            await site.ask(REINDEX, source),
            await site.ask(CHECK),
        ]
        found = await site.carried(*numbers)
    finally:
        holding.go.set()
        made = await asyncio.wait_for(running, 60)
        await client.aclose()
    assert [report(each) for each in found] == [("failed", "busy", None)] * 3
    assert (await world.index(), made.catch_up_failed) == (made.index, 0)
    assert await world.rows("SELECT 1 FROM jobs") == []


@pytest.mark.parametrize(
    ("state", "same", "busy"),
    [
        *(("queued", True, True), ("running", True, True), ("failed", True, True)),
        *(("succeeded", True, False), ("dead", True, False), ("queued", False, False)),
    ],
)
async def test_one_reindex_of_a_source_at_a_time(
    site: Site, state: str, same: bool, busy: bool
) -> None:
    source, other = await site.indexed_source(), await site.world.source()
    async with site.world.connect() as conn:
        job = await reindex_job.request(conn, source if same else other)
    lease = "lease_owner = 'w', lease_until = now()" if state == "running" else "lease_owner = NULL"
    await site.world.execute(f"UPDATE jobs SET state = %s, {lease} WHERE id = %s", state, job)
    await site.world.execute("UPDATE search_index_entries SET index_name = 'there'")
    (found,) = await site.carried(await site.ask(REINDEX, source))
    jobs = await site.world.rows("SELECT count(*) FROM jobs")
    marked = await site.world.rows("SELECT DISTINCT index_name FROM search_index_entries")
    if busy:
        assert report(found) == ("failed", "busy", None)
        assert (jobs, marked) == ([(1,)], [("there",)])
    else:
        assert report(found)[0] == "done"
        assert (jobs, marked) == ([(2,)], [("",)])


async def test_busy_when_index_jobs_keep_the_index(site: Site) -> None:
    await site.indexed_source()
    old = await site.world.index()
    async with site.world.connect() as holder, index_locks.shared_index_lock(holder):
        (found,) = await site.carried(await site.ask({**REBUILD, "lock_wait_seconds": 1}))
    assert report(found) == ("failed", "busy", None)
    assert await site.world.index() == old


async def test_a_rebuild_whose_catch_up_fails_is_incomplete(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = [await site.indexed_source(), await site.indexed_source("three")]
    old = await site.world.index()
    real = index_job.index_source

    async def failing(env: Any, embedder: Any, client: Any, source: UUID, **more: Any) -> None:
        if source == sources[0]:
            raise RuntimeError(CANARY)
        await real(env, embedder, client, source, **more)

    monkeypatch.setattr(index_job, "index_source", failing)
    (found,) = await site.carried(await site.ask(REBUILD))
    new = await site.world.index()
    outcome, code, numbers = report(found)
    assert new != old
    assert (found.state, found.failed_code, outcome, code) == (
        *("failed", "incomplete"),
        *("failed", "incomplete"),
    )
    assert (numbers["index"], numbers["catch_up_failed"], numbers["documents"]) == (new, 1, 3)
    assert CANARY not in str(found.result)


# --- what is left behind, and what is said --------------------------------------------------------


@pytest.mark.parametrize("where", ["before", "after"])
async def test_a_cancelled_rebuild_leaves_nothing_that_refuses_the_next(
    site: Site, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The lease is over while it works. The worker goes on, so no lock and no connection may stay
    behind in it, and the next rebuild is carried out by the same process."""
    source = await site.indexed_source()
    held = asyncio.Event()

    def client(settings: Settings) -> OpenSearchClient:
        """The first rebuild is held, and no other."""
        return OpenSearchClient(settings, None if held.is_set() else Holding(where, held.set))

    pools: list[db.Database] = []  # kept, so that no connection ends by being collected

    class Kept(db.Database):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings)
            pools.append(self)

    monkeypatch.setattr(db, "Database", Kept)
    monkeypatch.setattr(rebuild_index, "OpenSearchClient", client)
    monkeypatch.setattr("brain.core.operator_request_loop.EXTEND_SECONDS", 0.05)
    monkeypatch.setattr("brain.core.operator_request_loop.EVERY_SECONDS", 0.05)
    number = await site.ask(REBUILD)
    async with site.loop():
        await asyncio.wait_for(held.wait(), 60)
        assert (await site.world.rows(LOCKS))[0][0] > 0
        await site.world.execute(
            "UPDATE operator_requests SET lease_until = now() - interval '1 second'"
        )
        found = await site.ended(number)
        assert report(found) == ("unknown", "stopped", None)
        assert await site.world.rows(LOCKS) == [(0,)]
        others = "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'brain' "
        own = "AND datname = current_database()"
        async with asyncio.timeout(30):
            while await site.world.rows(others + own) != [(0,)]:
                await asyncio.sleep(0.02)
        assert (await site.ended(await site.ask(REBUILD))).state == "done"
        assert (await site.ended(await site.ask(REINDEX, source))).state == "done"


LETS_GO = {"the grant": "pg_try_advisory_lock(", "the release": "pg_advisory_unlock("}
"""The statement on the rebuild lock that the cancellation meets."""


@pytest.mark.parametrize("met", LETS_GO)
async def test_a_lease_lost_at_the_rebuild_lock_leaves_it_to_the_next(
    site: Site, monkeypatch: pytest.MonkeyPatch, met: str
) -> None:
    """The cancellation comes when the database has granted the lock and nobody knows it yet, or
    when the release was not sent yet (M12-89). No session has the lock when the pool closes, and
    the next rebuild of the same process is no ``RebuildBusy``."""
    await site.indexed_source()
    held = asyncio.Event()
    left: list[Any] = []
    execute, close = psycopg.AsyncConnection.execute, db.Database.close

    async def cut(self: Any, query: Any, params: Any = None, **more: Any) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if held.is_set() or LETS_GO[met] not in text or params != (index_locks.REBUILD_LOCK,):
            return await execute(self, query, params, **more)
        if met == "the grant":
            await execute(self, query, params, **more)
        held.set()
        return await asyncio.Event().wait()

    async def look(self: db.Database) -> None:
        with contextlib.suppress(TimeoutError):  # a session ends a moment after its connection
            async with asyncio.timeout(10):
                while (now := await site.world.rows(LOCKS)) != [(0,)]:
                    await asyncio.sleep(0.02)
        left.append(now)
        await close(self)

    monkeypatch.setattr(psycopg.AsyncConnection, "execute", cut)
    monkeypatch.setattr(db.Database, "close", look)
    monkeypatch.setattr("brain.core.operator_request_loop.EXTEND_SECONDS", 0.05)
    number = await site.ask(REBUILD)
    async with site.loop():
        await asyncio.wait_for(held.wait(), 60)
        after = await site.ask(REBUILD)
        await site.world.execute(
            "UPDATE operator_requests SET lease_until = now() - interval '1 second' "
            "WHERE number = %s",
            number,
        )
        assert report(await site.ended(number)) == ("unknown", "stopped", None)
        assert left == [[(0,)]]
        found = await site.ended(after)
        assert (found.state, found.failed_code) == ("done", None)


async def test_a_connection_goes_with_its_lock_also_when_its_end_is_cut(site: Site) -> None:
    """A second cancellation can come while the first is still being cleaned up."""
    inside = asyncio.Event()

    async def work() -> None:
        async with operator_request_process.connected(Own(site.settings())) as conn:
            await conn.execute("SELECT pg_advisory_lock(7)")
            real = psycopg.AsyncConnection.rollback

            async def slow(self: Any) -> None:
                inside.set()
                await asyncio.sleep(60)
                await real(self)

            conn.rollback = slow.__get__(conn)  # type: ignore[method-assign]
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    async with asyncio.timeout(30):
        while await site.world.rows(LOCKS) != [(1,)]:
            await asyncio.sleep(0.02)
        task.cancel()
        await inside.wait()
        task.cancel()
        await asyncio.wait({task})
        while await site.world.rows(LOCKS) != [(0,)]:
            await asyncio.sleep(0.02)


async def test_what_a_rebuild_needs_is_built_when_it_begins(
    site: Site, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    def broken(settings: object) -> OpenSearchClient:
        raise RuntimeError(CANARY)

    monkeypatch.setattr(rebuild_index, "OpenSearchClient", broken)
    source = await site.world.source()
    await site.world.execute("UPDATE sources SET name = %s", f"{CANARY}-name")
    rebuild, other = await site.ask(REBUILD), await site.ask(REINDEX, source)
    found = await site.carried(rebuild, other)
    assert [each.failed_code for each in found] == ["error", None]
    assert report(found[0]) == ("unknown", "error", {"error_class": "RuntimeError"})
    said = "".join(f"{r.getMessage()} {r.exc_text} {vars(r)}" for r in caplog.records)
    assert "RuntimeError" in said
    assert CANARY not in said + "".join(str(each.result) for each in found)


async def test_a_stop_while_the_pool_closes_leaves_no_connection(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    closing, go = asyncio.Event(), asyncio.Event()
    pools: list[db.Database] = []  # kept, so that no connection ends by being collected
    close = db.Database.close

    async def held(self: db.Database) -> None:
        pools.append(self)
        closing.set()
        await go.wait()
        await close(self)

    monkeypatch.setattr(db.Database, "close", held)
    number = await site.ask(CHECK)
    async with site.loop() as stop:
        await asyncio.wait_for(closing.wait(), 30)
        stop.set()
        await asyncio.sleep(0.05)  # the cancellation has come to the closing
        go.set()
    assert (await site.get(number)).state in ("done", "failed")
    assert len(pools) == 1
    open_ones = (
        "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'brain' "
        "AND datname = current_database() AND state <> 'active'"
    )
    async with asyncio.timeout(10):  # the server ends a session a moment after its client
        while await site.world.rows(open_ones) != [(0,)]:
            await asyncio.sleep(0.02)


async def test_a_stop_waits_for_the_closing_and_does_not_log_its_error(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun, go = asyncio.Event(), asyncio.Event()

    async def fails(self: db.Database) -> None:
        begun.set()
        await go.wait()
        raise RuntimeError(CANARY)

    monkeypatch.setattr(db.Database, "close", fails)
    task = asyncio.create_task(rebuild_index._close(db.Database.__new__(db.Database)))
    await begun.wait()
    task.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    assert not task.done()  # so the request does not end before the pool has closed
    go.set()
    await asyncio.wait({task})
    assert task.cancelled()
    del task
    gc.collect()  # what nobody looked at is logged when it is collected
    assert CANARY not in caplog.text


async def test_a_loop_that_does_not_end_is_left_behind(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert request_steps.STOP_SECONDS == 5
    monkeypatch.setattr(request_steps, "STOP_SECONDS", 0.05)
    begun, release = asyncio.Event(), asyncio.Event()

    async def stubborn(request: object, ended: object) -> str | None:
        begun.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue
        return "busy"

    number = await site.ask(CHECK)
    stop = asyncio.Event()
    others = asyncio.all_tasks()
    task = asyncio.create_task(request_steps.run(site.settings(), stop, carry_out=stubborn))
    await asyncio.wait_for(begun.wait(), 30)
    stop.set()
    await asyncio.wait_for(task, 30)
    left = asyncio.all_tasks() - others
    release.set()
    await asyncio.wait_for(asyncio.wait(left), 30)
    assert (await site.get(number)).state == "running"  # nothing writes its end after that
