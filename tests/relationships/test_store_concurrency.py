"""M09-2 criterion 5: interleavings forced with open transactions (no sleep as synchronisation).

A writer holds its transaction open at the point of interest; the other is started as a task and
the test waits until PostgreSQL reports it blocked on a lock (a condition, polled), then the first
commits.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import psycopg
import pytest

from brain.relationships import store
from brain.relationships.errors import StoreBusy
from tests.relationships.support import AConn, claim, count, new_doc

pytestmark = pytest.mark.anyio
LINK = frozenset({"link"})


@asynccontextmanager
async def connection(url: str, **settings: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        for name, value in settings.items():
            await conn.execute(f"SET {name} = '{value}'")
        yield conn


async def until_blocked(observer: AConn, victim: AConn) -> None:
    """Wait until the backend of ``victim`` waits for a lock."""
    pid = victim.info.backend_pid
    for _ in range(2000):
        cursor = await observer.execute(
            "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid,)
        )
        row = await cursor.fetchone()
        if row is not None and row[0] == "Lock":
            return
        await asyncio.sleep(0.005)
    raise AssertionError("the second writer never blocked")


async def no_orphans(conn: AConn, subject: UUID) -> None:
    assert (
        await count(
            conn,
            "relationships r",
            "r.subject_asset_id = %s AND NOT EXISTS (SELECT 1 FROM relationship_evidence e "
            "WHERE e.relationship_id = r.id)",
            (subject,),
        )
        == 0
    )


async def test_two_evidence_assets_claim_one_new_relationship(
    aconn: AConn, source_id: UUID, migrated_database_url: str
) -> None:
    subject, one, two = [await new_doc(aconn, source_id) for _ in range(3)]
    async with (
        connection(migrated_database_url) as first,
        connection(migrated_database_url) as second,
    ):
        async with first.transaction():
            await store.record(first, one.ref, LINK, [claim(subject.asset_id)])
            racer = asyncio.create_task(
                store.record(second, two.ref, LINK, [claim(subject.asset_id)])
            )
            await until_blocked(aconn, second)
        done = await racer
    assert (done.status, done.added) == ("written", 1)
    assert await count(aconn, "relationships", "subject_asset_id = %s", (subject.asset_id,)) == 1
    assert (
        await count(
            aconn,
            "relationship_evidence",
            "evidence_asset_id = ANY(%s)",
            ([one.asset_id, two.asset_id],),
        )
        == 2
    )
    await no_orphans(aconn, subject.asset_id)


async def test_a_write_that_empties_a_relationship_waits_for_one_that_adds(
    aconn: AConn, source_id: UUID, migrated_database_url: str
) -> None:
    subject, emptier, adder = [await new_doc(aconn, source_id) for _ in range(3)]
    await store.record(aconn, emptier.ref, LINK, [claim(subject.asset_id)])
    async with (
        connection(migrated_database_url) as first,
        connection(migrated_database_url) as second,
    ):
        async with first.transaction():
            await store.record(first, adder.ref, LINK, [claim(subject.asset_id, line=4)])
            racer = asyncio.create_task(store.record(second, emptier.ref, LINK, []))
            await until_blocked(aconn, second)
        done = await racer
    assert (done.status, done.removed) == ("written", 1)
    assert await count(aconn, "relationships", "subject_asset_id = %s", (subject.asset_id,)) == 1
    assert (
        await count(aconn, "relationship_evidence", "evidence_asset_id = %s", (adder.asset_id,))
        == 1
    )
    await no_orphans(aconn, subject.asset_id)


async def test_a_write_that_adds_waits_for_one_that_empties(
    aconn: AConn, source_id: UUID, migrated_database_url: str
) -> None:
    subject, emptier, adder = [await new_doc(aconn, source_id) for _ in range(3)]
    await store.record(aconn, emptier.ref, LINK, [claim(subject.asset_id)])
    async with (
        connection(migrated_database_url) as first,
        connection(migrated_database_url) as second,
    ):
        async with first.transaction():
            await store.record(first, emptier.ref, LINK, [])
            racer = asyncio.create_task(
                store.record(second, adder.ref, LINK, [claim(subject.asset_id)])
            )
            await until_blocked(aconn, second)
        done = await racer
    assert (done.status, done.added) == ("written", 1)
    assert await count(aconn, "relationships", "subject_asset_id = %s", (subject.asset_id,)) == 1
    assert (
        await count(aconn, "relationship_evidence", "evidence_asset_id = %s", (adder.asset_id,))
        == 1
    )
    await no_orphans(aconn, subject.asset_id)


async def test_writers_touching_the_same_relationships_in_opposite_orders_do_not_deadlock(
    aconn: AConn, source_id: UUID, migrated_database_url: str
) -> None:
    subject, seed, one, two = [await new_doc(aconn, source_id) for _ in range(4)]
    keys = [f"url:k{n}" for n in range(6)]
    await store.record(aconn, seed.ref, LINK, [claim(subject.asset_id, k) for k in keys])
    async with (
        connection(migrated_database_url) as first,
        connection(migrated_database_url) as second,
    ):
        for round_ in range(12):
            forward = [claim(subject.asset_id, k, line=round_ + 1) for k in keys]
            backward = [claim(subject.asset_id, k, line=round_ + 50) for k in reversed(keys)]
            a, b = await asyncio.gather(
                store.record(first, one.ref, LINK, forward),
                store.record(second, two.ref, LINK, backward),
            )
            assert a.status == b.status == "written"
    assert (
        await count(aconn, "relationship_evidence", "evidence_asset_id = %s", (one.asset_id,)) == 6
    )
    assert (
        await count(aconn, "relationship_evidence", "evidence_asset_id = %s", (two.asset_id,)) == 6
    )
    assert (
        await count(aconn, "relationship_evidence", "evidence_asset_id = %s", (seed.asset_id,)) == 6
    )
    await no_orphans(aconn, subject.asset_id)


async def test_a_lost_race_is_retried_and_then_reported_as_busy(
    aconn: AConn, source_id: UUID, migrated_database_url: str
) -> None:
    subject, holder, loser = [await new_doc(aconn, source_id) for _ in range(3)]
    await store.record(aconn, holder.ref, LINK, [claim(subject.asset_id)])
    async with (
        connection(migrated_database_url) as first,
        connection(migrated_database_url, lock_timeout="50ms") as second,
        first.transaction(),
    ):
        await store.record(first, holder.ref, LINK, [claim(subject.asset_id, line=2)])
        with pytest.raises(StoreBusy):
            await store.record(second, loser.ref, LINK, [claim(subject.asset_id)])
    assert (
        await count(aconn, "relationship_evidence", "evidence_asset_id = %s", (loser.asset_id,))
        == 0
    )
