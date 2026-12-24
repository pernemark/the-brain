"""The record of the last purge (M12-24 decisions 1 and 2), on real PostgreSQL. Synthetic data."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from brain.core.catalog import purge_runs

pytestmark = pytest.mark.anyio

AConn = psycopg.AsyncConnection[Any]
STARTED = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
COUNTS = (
    "due_deleted",
    "due_retired",
    "due_removed",
    "left_deleted",
    "left_retired",
    "left_removed",
)
ROW = f"SELECT started_at, finished_at, last_success_at, failed_steps, {', '.join(COUNTS)} FROM "


@pytest.fixture
async def own(own_database_url: str) -> AsyncIterator[AConn]:
    """Not in autocommit, as the command's connection."""
    async with await psycopg.AsyncConnection.connect(own_database_url) as conn:
        yield conn


async def rows(conn: AConn) -> list[tuple[Any, ...]]:
    async with conn.transaction():
        return await (await conn.execute(f"{ROW}purge_record".encode())).fetchall()


async def write(conn: AConn, failed: int, first: int, started: datetime = STARTED) -> None:
    await purge_runs.record(
        conn,
        started_at=started,
        failed_steps=failed,
        due_deleted=first,
        due_retired=first + 1,
        due_removed=first + 2,
        left_deleted=first + 3,
        left_retired=first + 4,
        left_removed=first + 5,
    )


async def test_one_row_that_each_run_replaces(own: AConn) -> None:
    await write(own, 2, 0)
    ((started, finished, success, failed, *counts),) = await rows(own)
    assert (started, success, failed, counts) == (STARTED, None, 2, [0, 1, 2, 3, 4, 5])
    assert finished > STARTED

    await write(own, 0, 10, STARTED + timedelta(days=1))
    ((started, finished, success, failed, *counts),) = await rows(own)
    assert (started, failed, counts) == (STARTED + timedelta(days=1), 0, [10, 11, 12, 13, 14, 15])
    assert success == finished

    await write(own, 1, 20)
    ((_, later, kept, failed, *counts),) = await rows(own)
    assert (kept, failed, counts) == (success, 1, [20, 21, 22, 23, 24, 25])
    assert later > finished


@pytest.mark.parametrize("column", [*COUNTS, "failed_steps"])
async def test_a_negative_count_is_refused(own: AConn, column: str) -> None:
    await write(own, 0, 0)
    before = await rows(own)
    with pytest.raises(psycopg.errors.CheckViolation):
        async with own.transaction():
            await own.execute(f"UPDATE purge_record SET {column} = -1".encode())
    assert await rows(own) == before


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("UPDATE purge_record SET id = false", psycopg.errors.CheckViolation),
        (
            "INSERT INTO purge_record SELECT * FROM purge_record",
            psycopg.errors.UniqueViolation,
        ),
        (
            "UPDATE purge_record SET last_success_at = finished_at + interval '1 second'",
            psycopg.errors.CheckViolation,
        ),
    ],
)
async def test_a_second_row_and_a_later_success_are_refused(
    own: AConn, change: str, error: type[psycopg.Error]
) -> None:
    await write(own, 0, 0)
    before = await rows(own)
    with pytest.raises(error):
        async with own.transaction():
            await own.execute(change.encode())
    assert await rows(own) == before
