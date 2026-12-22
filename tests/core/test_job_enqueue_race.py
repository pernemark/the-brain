"""``enqueue`` when the conflicting job is deleted before it is re-read (M01-11 criterion 3, issue
#255). Real PostgreSQL. Synthetic keys and payloads only.

A proxy for the caller's connection runs a hook on a second connection just before the insert or the
re-read, so the window between the two statements is reached without timing.

Mutations: ``ENQUEUE_ATTEMPTS = 1`` (the purge-in-the-window tests raise ``JobError``), an unbounded
loop (the bound test times out), a retry of the re-read alone (the purge-in-the-window test), and a
retry after the transaction block has ended (the every-statement-inside test)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.config import Settings
from brain.core import job_retention, jobs
from tests.core.maintenance_support import DAY, NOW, AConn, Db

pytestmark = pytest.mark.anyio
KEY = "synthetic:race"
KIND = "synthetic-kind"
PAYLOAD = {"note": "synthetic-payload"}
RUN_AFTER = NOW + timedelta(minutes=5)
OLD = NOW - 60 * DAY  # past both retention windows

Hook = Callable[[AConn], Awaitable[None]]


class Proxy:
    """A real connection that runs a hook before each insert or re-read and counts them."""

    def __init__(
        self,
        conn: AConn,
        other: AConn,
        *,
        before_insert: Hook | None = None,
        before_reread: Hook | None = None,
    ) -> None:
        self._conn = conn
        self._other = other
        self._before_insert = before_insert
        self._before_reread = before_reread
        self.inserts = 0
        self.rereads = 0
        self.statuses: list[TransactionStatus] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    async def execute(self, query: Any, params: Any = None, **kwargs: Any) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        hook = None
        if text.startswith("INSERT INTO jobs "):
            self.inserts += 1
            hook = self._before_insert
        elif text.startswith("SELECT id FROM jobs WHERE idempotency_key"):
            self.rereads += 1
            hook = self._before_reread
        if hook is not None:
            await hook(self._other)
        self.statuses.append(self._conn.info.transaction_status)
        return await self._conn.execute(query, params, **kwargs)


async def enqueue(proxy: Proxy) -> UUID:
    return await jobs.enqueue(
        cast(AConn, proxy), KIND, PAYLOAD, KEY, run_after=RUN_AFTER, clock=lambda: NOW
    )


@pytest.fixture
async def conns(mdb: Db) -> AsyncIterator[tuple[AConn, AConn]]:
    """The caller's connection and the hook's, both autocommit."""
    async with (
        await psycopg.AsyncConnection.connect(mdb.url, autocommit=True) as caller,
        await psycopg.AsyncConnection.connect(mdb.url, autocommit=True) as other,
    ):
        yield caller, other


class Purge:
    """The hook of a retention purge that runs once, before the first re-read."""

    def __init__(self) -> None:
        self.runs = 0
        self.purged = 0

    async def __call__(self, other: AConn) -> None:
        if self.runs:
            return
        self.runs += 1
        self.purged = await job_retention.purge(other, NOW, Settings())


async def rows(mdb: Db) -> list[tuple[Any, ...]]:
    return await mdb.rows(
        "SELECT id, state, attempts, kind, payload, run_after FROM jobs WHERE idempotency_key = %s",
        KEY,
    )


async def test_a_job_purged_in_the_window_is_inserted_again(
    mdb: Db, conns: tuple[AConn, AConn]
) -> None:
    old = await mdb.job(KEY, "succeeded", updated_at=OLD)
    purge = Purge()
    proxy = Proxy(*conns, before_reread=purge)
    new = await enqueue(proxy)
    assert purge.runs == 1
    assert purge.purged >= 1
    assert (proxy.inserts, proxy.rereads) == (2, 1)
    assert new != old
    assert await rows(mdb) == [(new, "queued", 0, KIND, PAYLOAD, RUN_AFTER)]


@pytest.mark.parametrize("commit", [False, True], ids=["rollback", "commit"])
async def test_the_retry_stays_inside_the_callers_transaction(
    mdb: Db, conns: tuple[AConn, AConn], commit: bool
) -> None:
    caller, other = conns
    old = await mdb.job(KEY, "succeeded", updated_at=OLD)
    purge = Purge()
    proxy = Proxy(caller, other, before_reread=purge)
    async with caller.transaction():
        new = await enqueue(proxy)
        if not commit:
            raise psycopg.Rollback
    assert purge.runs == 1
    assert purge.purged >= 1
    assert (proxy.inserts, proxy.rereads) == (2, 1)
    assert new != old
    expected = [(new, "queued", 0, KIND, PAYLOAD, RUN_AFTER)] if commit else []
    assert await rows(mdb) == expected


async def test_every_insert_and_reread_runs_inside_the_block_enqueue_opens(
    mdb: Db, conns: tuple[AConn, AConn]
) -> None:
    await mdb.job(KEY, "succeeded", updated_at=OLD)
    purge = Purge()
    proxy = Proxy(*conns, before_reread=purge)
    await enqueue(proxy)
    assert purge.runs == 1
    assert (proxy.inserts, proxy.rereads) == (2, 1)
    assert proxy.statuses == [TransactionStatus.INTRANS] * 3


async def test_a_key_that_is_always_gone_at_the_reread_ends_after_the_bound(
    mdb: Db, conns: tuple[AConn, AConn]
) -> None:
    async def appear(other: AConn) -> None:
        await other.execute(
            "INSERT INTO jobs (kind, payload, idempotency_key, state, run_after, created_at, "
            "updated_at) VALUES ('flapping', '{}', %s, 'succeeded', %s, %s, %s)",
            (KEY, NOW, NOW, NOW),
        )

    async def vanish(other: AConn) -> None:
        await other.execute("DELETE FROM jobs WHERE idempotency_key = %s", (KEY,))

    proxy = Proxy(*conns, before_insert=appear, before_reread=vanish)
    with pytest.raises(jobs.JobError) as raised:
        await asyncio.wait_for(enqueue(proxy), 10)
    assert str(raised.value) == "job not found after a key conflict"
    assert (proxy.inserts, proxy.rereads) == (jobs.ENQUEUE_ATTEMPTS, jobs.ENQUEUE_ATTEMPTS)
    mine = "SELECT count(*) FROM jobs WHERE payload = %s::jsonb"
    assert await mdb.one(mine, json.dumps(PAYLOAD)) == 0


async def test_a_fresh_key_is_inserted_at_once(mdb: Db, conns: tuple[AConn, AConn]) -> None:
    proxy = Proxy(*conns)
    new = await enqueue(proxy)
    assert (proxy.inserts, proxy.rereads) == (1, 0)
    assert await rows(mdb) == [(new, "queued", 0, KIND, PAYLOAD, RUN_AFTER)]


@pytest.mark.parametrize("state", ["queued", "succeeded"])
async def test_an_existing_job_is_returned_and_left_as_it_is(
    mdb: Db, conns: tuple[AConn, AConn], state: str
) -> None:
    old = await mdb.job(KEY, state, updated_at=NOW)
    before = await mdb.rows("SELECT * FROM jobs ORDER BY id")
    proxy = Proxy(*conns)
    assert await enqueue(proxy) == old
    assert (proxy.inserts, proxy.rereads) == (1, 1)
    assert await mdb.rows("SELECT * FROM jobs ORDER BY id") == before
