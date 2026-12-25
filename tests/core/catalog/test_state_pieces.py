"""The reads of a source's state take their rows in pieces (``docs/work/M12-70.md`` criteria 1, 3
and 4): the answer is that of before, it is of one moment, and a cancellation between two pieces
leaves the connection usable.

Real PostgreSQL, synthetic data only. ``Watched`` runs a step after a piece was taken, so nothing
here waits or depends on the machine's speed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import fields
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from brain.core.catalog import evidence, pieces, snapshot, sources
from brain.core.catalog.evidence import CurrentEvidence
from brain.core.catalog.snapshot import AssetState, source_state
from tests.core import state_support as state
from tests.core.catalog.conftest import AConn
from tests.core.listing_support import beside

pytestmark = pytest.mark.anyio

SIZES = [0, 1, 999, 1000, 1001, 2500]
_LIVE = " WHERE a.source_id = %s AND a.deleted_at IS NULL"
_REPEATABLE = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

Read = Callable[[Any, UUID], Awaitable[Mapping[Any, Any]]]


# --- the two reads as they were before M12-70 -----------------------------------------------------


async def state_before(conn: AConn, source_id: UUID) -> dict[str, AssetState]:
    cursor = await conn.execute(snapshot._STATE + _LIVE, (source_id,))
    found = [
        AssetState(
            UUID(str(row[0])),
            row[1],
            row[2],
            None if row[3] is None else UUID(str(row[3])),
            int(row[5]),
            row[6],
            row[7],
            row[8],
            row[4],
            row[9],
            row[10],
            None if row[11] is None else UUID(str(row[11])),
        )
        for row in await cursor.fetchall()
    ]
    return {one.external_id: one for one in found}


async def evidence_before(conn: AConn, source_id: UUID) -> dict[UUID, CurrentEvidence]:
    cursor = await conn.execute(
        "SELECT a.id, e.status, e.read_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id " + _LIVE,
        (source_id,),
    )
    return {UUID(str(row[0])): CurrentEvidence(row[1], row[2]) for row in await cursor.fetchall()}


READS: list[tuple[Read, Read]] = [
    (source_state, state_before),
    (evidence.current_of_source, evidence_before),
]
BOTH = pytest.mark.parametrize(("read", "before"), READS, ids=["state", "evidence"])


def typed(found: Mapping[Any, Any]) -> dict[tuple[type, Any], Any]:
    """Every value with its class: the key, the object and each of its fields."""
    return {
        (type(key), key): (
            type(value),
            [(f.name, type(v), v) for f in fields(value) for v in [getattr(value, f.name)]],
        )
        for key, value in found.items()
    }


# --- criterion 1 ----------------------------------------------------------------------------------


async def mixed_source(conn: AConn, live: int, *, all_evidenced: bool) -> UUID:
    """``live`` live assets with and without revision, collection, coverage and (unless
    ``all_evidenced``) evidence; deleted and purged assets beside them."""
    source_id = await state.new_source(conn)
    collection = await sources.upsert_collection(conn, source_id, "c1", "Docs")
    await state.assets(conn, source_id, "e", live)
    await state.assets(conn, source_id, "gone", 7, deleted=True)
    await state.assets(conn, source_id, "purged", 5, deleted=True)
    nth = "right(external_id, 1)::int % {} <> 0"
    await state.changes(conn, source_id, "added", "k1")
    await state.changes(conn, source_id, "changed", "k2", "right(a.external_id, 1)::int % 5 = 0")
    await state.changes(conn, source_id, "deleted", "k3", "a.deleted_at IS NOT NULL")
    purged = "external_id NOT LIKE 'purged%'"  # a tombstone has no revision and no evidence
    await state.revisions(conn, source_id, f"{nth.format(4)} AND {purged}")
    some = "TRUE" if all_evidenced else nth.format(2)
    await state.evidence(conn, source_id, f"{some} AND {purged}")
    await conn.execute(
        "UPDATE assets SET collection_id = %s "
        "WHERE source_id = %s AND right(external_id, 1)::int %% 3 <> 0 "
        "AND external_id NOT LIKE 'purged%%'",
        (collection.id, source_id),
    )
    await conn.execute(
        "INSERT INTO coverage_items (asset_id, source_id, state, updated_at) "
        "SELECT id, source_id, 'indexed', now() FROM assets "
        "WHERE source_id = %s AND deleted_at IS NULL AND right(external_id, 1)::int %% 6 <> 0",
        (source_id,),
    )
    return source_id


@pytest.mark.parametrize("all_evidenced", [True, False], ids=["evidenced", "some"])
@pytest.mark.parametrize("live", SIZES)
async def test_both_reads_give_what_they_gave_before(
    aconn: AConn, live: int, all_evidenced: bool
) -> None:
    """Mutations: the last, partly filled piece left out; a full piece taken for the last one."""
    other = await mixed_source(aconn, 3, all_evidenced=True)
    source_id = await mixed_source(aconn, live, all_evidenced=all_evidenced)
    found = await source_state(aconn, source_id)
    assert len(found) == live
    assert typed(found) == typed(await state_before(aconn, source_id))
    current = await evidence.current_of_source(aconn, source_id)
    assert len(current) == (live if all_evidenced else sum(n % 10 % 2 for n in range(live)))
    assert typed(current) == typed(await evidence_before(aconn, source_id))
    elsewhere = await source_state(aconn, other)
    assert not {one.id for one in elsewhere.values()} & {one.id for one in found.values()}
    assert not {one.id for one in elsewhere.values()} & set(current)


# --- criterion 3 ----------------------------------------------------------------------------------


class Watched:
    """A connection that runs ``after`` once, after the first piece that any of its statements
    hands over. ``pieces`` counts them all."""

    def __init__(self, conn: AConn, after: Callable[[], Awaitable[None]]) -> None:
        self._conn = conn
        self._after: Callable[[], Awaitable[None]] | None = after
        self.pieces = 0

    async def execute(self, query: Any, params: Any = None) -> Any:
        return _Cursor(self, await self._conn.execute(query, params))

    async def taken(self) -> None:
        self.pieces += 1
        after, self._after = self._after, None
        if after is not None:
            await after()

    @property
    def ran(self) -> bool:
        return self._after is None


class _Cursor:
    def __init__(self, watched: Watched, cursor: Any) -> None:
        self._watched = watched
        self._cursor = cursor

    async def fetchmany(self, size: int) -> list[Any]:
        rows: list[Any] = await self._cursor.fetchmany(size)
        await self._watched.taken()
        return rows

    async def fetchall(self) -> list[Any]:
        rows: list[Any] = await self._cursor.fetchall()
        await self._watched.taken()
        return rows

    async def fetchone(self) -> Any:
        return await self._cursor.fetchone()


async def commit_news(conn: AConn, source_id: UUID, name: str, victim: str) -> None:
    """A new asset with evidence, a deletion, and new evidence for another asset, all late in
    every order of the source's assets."""
    async with conn.transaction():
        await state.assets(conn, source_id, name, 1)
        await state.evidence(conn, source_id, f"external_id LIKE '{name}%'")
        await conn.execute(
            "UPDATE assets SET deleted_at = now() WHERE source_id = %s AND external_id = %s",
            (source_id, victim),
        )
        await state.evidence(conn, source_id, "external_id IN ('e002497', 'e002496')")


async def large_source(conn: AConn) -> UUID:
    source_id = await state.new_source(conn)
    await state.assets(conn, source_id, "e", 2500)
    await state.changes(conn, source_id, "added", "k1")
    await state.evidence(conn, source_id)
    return source_id


@BOTH
async def test_a_read_alone_is_of_one_moment_without_a_transaction(
    aconn: AConn,
    connect: Callable[[], Awaitable[AConn]],
    read: Read,
    before: Read,
) -> None:
    """On an autocommit connection only the one statement holds the answer together. Mutation: a
    statement for each piece."""
    source_id = await large_source(aconn)
    writer = await connect()
    expected = typed(await before(aconn, source_id))

    async def commit() -> None:
        await commit_news(writer, source_id, "zzz", "e002499")

    watched = Watched(aconn, commit)
    found = await read(watched, source_id)
    assert watched.ran
    assert watched.pieces == 3
    assert typed(found) == expected
    assert typed(await before(aconn, source_id)) != expected  # the commit was one that shows


async def test_the_two_reads_of_a_snapshot_show_nothing_of_commits_between_them(
    aconn: AConn, connect: Callable[[], Awaitable[AConn]]
) -> None:
    """As the reconcile reads: one ``REPEATABLE READ`` transaction; commits between two pieces of
    each read and between the reads."""
    source_id = await large_source(aconn)
    reader, writer = await connect(), await connect()
    expected_state = typed(await state_before(aconn, source_id))
    expected_evidence = typed(await evidence_before(aconn, source_id))
    done: list[str] = []

    def commit(name: str, victim: str) -> Callable[[], Awaitable[None]]:
        async def run() -> None:
            await commit_news(writer, source_id, name, victim)
            done.append(name)

        return run

    async with reader.transaction():
        await reader.execute(_REPEATABLE)
        _, found = await snapshot.take(Watched(reader, commit("x", "e002499")), source_id)  # type: ignore[arg-type]
        await commit("y", "e002498")()
        watched = Watched(reader, commit("z", "e002495"))
        current = await evidence.current_of_source(watched, source_id)  # type: ignore[arg-type]
    assert done == ["x", "y", "z"]
    assert typed(found) == expected_state
    assert typed(current) == expected_evidence


# --- criterion 4 ----------------------------------------------------------------------------------


@BOTH
async def test_a_cancellation_between_two_pieces_leaves_the_connection_usable(
    aconn: AConn, migrated_database_url: str, read: Read, before: Read
) -> None:
    """The task is cancelled after the first piece, so the cancellation arrives at the turn: no
    further piece is taken, nothing is handed over, and the pool gets the same connection back."""
    source_id = await large_source(aconn)
    pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]] = AsyncConnectionPool(
        migrated_database_url, kwargs={"autocommit": True}, min_size=1, max_size=1, open=False
    )
    await pool.open(wait=True)
    try:
        backends: list[int] = []
        watched: list[Watched] = []
        returned: list[Mapping[Any, Any]] = []

        async def reading() -> None:
            async def cancel() -> None:
                task.cancel()

            async with pool.connection() as conn, conn.transaction():
                backends.append(conn.info.backend_pid)
                await conn.execute(_REPEATABLE)
                watched.append(Watched(conn, cancel))
                returned.append(await read(watched[0], source_id))

        task = asyncio.create_task(reading())
        with pytest.raises(asyncio.CancelledError):
            await task
        assert watched[0].pieces == 1
        assert not returned
        async with pool.connection() as conn:
            assert conn.info.backend_pid == backends[0]
            assert conn.info.transaction_status == TransactionStatus.IDLE
            assert typed(await read(conn, source_id)) == typed(await before(conn, source_id))
    finally:
        await pool.close()


@BOTH
async def test_the_loop_gets_a_turn_after_each_piece_of_a_thousand_rows(
    aconn: AConn, read: Read, before: Read
) -> None:
    """A task of the test counts the turns of the loop; taking a piece gives it none. Mutation:
    no turn."""
    source_id = await large_source(aconn)
    turns: list[None] = []
    seen: list[int] = []

    async def nothing() -> None:
        pass

    class Counting(Watched):
        async def taken(self) -> None:
            seen.append(len(turns))
            await super().taken()

    async with beside(lambda: turns.append(None)):
        await read(Counting(aconn, nothing), source_id)
    assert pieces.PIECE == 1000
    assert len(seen) == 3  # 2,500 rows
    assert seen[0] < seen[1] < seen[2]
