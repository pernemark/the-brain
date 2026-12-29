"""The script of the journey does not begin when the hour has too few requests left, and says how
long it takes (``docs/work/M13-24.md`` criterion 11): with rows of this test, not of the stack.
Real PostgreSQL. Synthetic data."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.operator_request_support import put

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts/dev/operator_journey"))
from journey_bound import QUERY, refusal

pytestmark = pytest.mark.anyio


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


async def ends(conn: psycopg.AsyncConnection[tuple[object, ...]]) -> list[int]:
    cursor = await conn.execute(QUERY)
    return [int(str(row[0])) for row in await cursor.fetchall()]


async def test_the_hour_with_too_few_requests_left(url: str) -> None:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        assert refusal(30, await ends(conn)) is None
        # Seven that no longer count, one of another door, ten of 40 to 49 minutes ago.
        for _ in range(7):
            await put(conn, "withdrawn", asked="61 minutes")
        await put(conn, "withdrawn", channel="console")
        for minutes in range(40, 50):
            await put(conn, "withdrawn", asked=f"{minutes} minutes")
        found = await ends(conn)
        assert refusal(20, found) is None
        # One too many: it waits for the oldest to leave, 11 minutes.
        said = refusal(21, found)
        assert said is not None
        assert said.startswith("the run asks 21 requests and the hour has 20 left: wait ")
        assert 600 <= int(said.split()[-2]) <= 660
        # Three too many: for the third oldest, 13 minutes.
        said = refusal(23, found)
        assert said is not None
        assert 720 <= int(said.split()[-2]) <= 780
