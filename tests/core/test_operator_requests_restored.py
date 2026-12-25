"""A queue that a restore of the database brought back is emptied before any process starts (M13-21
decision 5; ``docs/work/M13-18.md``, amendment 3, point 8), by the function and by the statement of
each guide. Real PostgreSQL, synthetic data.

Mutations: the statement for one performer alone, and without the rows that a person confirmed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from brain.core import operator_requests
from brain.core.operator_request_policy import PERFORMERS
from tests.core.operator_request_loop_support import steps_of
from tests.core.operator_request_support import STORED, AConn, everything, put

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[2]
GUIDES = ("docs/developer-commands.md", "deploy/README.md")
STATEMENT = re.compile(r"```sql\n\s*(UPDATE operator_requests [^;]*;)\n\s*```")


async def empty(conn: AConn, by: str) -> None:
    if by == "function":
        assert await operator_requests.abandon_queued(conn) == 2 * len(PERFORMERS)
        return
    (statement,) = STATEMENT.findall((ROOT / by).read_text(encoding="utf-8"))
    await conn.execute(statement.encode())


@pytest.mark.parametrize("by", ["function", *GUIDES])
async def test_nothing_of_a_restored_queue_is_carried_out(requests_conn: AConn, by: str) -> None:
    conn = requests_conn
    queued = {}
    for performer in PERFORMERS:
        for person in (True, False):
            columns = await steps_of(conn, performer, person=person)
            number = await put(conn, "queued", needs_person=person, performer=performer, **columns)
            queued[number] = performer
    others = [await put(conn, state) for state in STORED if state not in ("queued", "too old")]
    before = [row for row in await everything(conn) if row[0]["number"] in others]
    await empty(conn, by)
    for number, performer in queued.items():
        assert await operator_requests.take(conn, performer) is None
        assert await operator_requests.start(conn, number, performer) is None
        assert not await operator_requests.extend(conn, number, performer)
    lines = await operator_requests.list_requests(conn, None, None, 100)
    assert {line.number: line.state for line in lines if line.number in queued} == dict.fromkeys(
        queued, "lost"
    )
    assert before == [row for row in await everything(conn) if row[0]["number"] in others]
