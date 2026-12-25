"""Rows of ``operator_requests`` in every state, made by statements that the table allows, with
times of the past where a test needs them (M13-16). No test waits for a time. Synthetic data."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

import psycopg

AConn = psycopg.AsyncConnection[Any]
Row = dict[str, Any]

DIGEST = "ab" * 32
OTHER_DIGEST = "cd" * 32
ASKER = "operator-mcp"
PERSON = "operator"
TEST = {"action": "test", "sample": 5, "timeout_seconds": 120}
ENABLE = {"action": "enable"}
RESULT: Row = {"steps": []}

# The stored state of each shown one.
STORED = {
    **{state: state for state in ("waiting", "queued", "running", "done", "failed")},
    **{"rejected": "rejected", "withdrawn": "withdrawn"},
    **{"expired": "waiting", "too old": "queued", "lost": "running"},
}


async def rows(conn: AConn, query: str, *values: object) -> list[tuple[Any, ...]]:
    return await (await conn.execute(query.encode(), values)).fetchall()


async def one(conn: AConn, query: str, *values: object) -> Any:
    ((value,),) = await rows(conn, query, *values)
    return value


# A clock for a session that looks names up in `moved` first. It is ahead by what another session
# has written, also in the middle of a statement, so no test waits for a time to pass.
CLOCK = """
CREATE SCHEMA moved;
CREATE TABLE moved.ahead AS SELECT interval '0' AS by;
CREATE FUNCTION moved.clock_timestamp() RETURNS timestamptz LANGUAGE plpgsql VOLATILE AS $$
BEGIN RETURN pg_catalog.clock_timestamp() + (SELECT by FROM moved.ahead); END $$;
"""
CLOCK_PATH = "moved, pg_catalog, public"


async def source(conn: AConn) -> UUID:
    return UUID(
        str(
            await one(
                conn,
                "INSERT INTO sources (name, connector_type) VALUES (%s, 'web') RETURNING id",
                f"source-{uuid4().hex}",
            )
        )
    )


async def insert(conn: AConn, *, asked: str = "0 hours", left: str = "", **columns: Any) -> int:
    """A new row by hand; ``asked`` ago, and ``left`` until it expires, which is
    without it 24 hours after it was asked for (both may be negative)."""
    values: Row = {
        **{"channel": "mcp", "asked_by": ASKER, "needs_person": True, "performer": "console"},
        **{"steps": [ENABLE], "source_id": None, "settings_digest": None},
        **columns,
    }
    values.setdefault("state", "waiting" if values["needs_person"] else "queued")
    if values["source_id"] is not None and "settings_digest" not in columns:
        values["settings_digest"] = DIGEST
    if values["steps"] is not None:
        values["steps"] = json.dumps(values["steps"])
    names = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    return int(
        await one(
            conn,
            f"INSERT INTO operator_requests ({names}, asked_at, expires_at) VALUES ({marks}, "
            f"now() - %s::interval, now() {'- %s::interval +' if left == '' else '+'} "
            "%s::interval) RETURNING number",
            *values.values(),
            asked,
            *([asked, "24 hours"] if left == "" else [left]),
        )
    )


async def update(conn: AConn, number: int, assignments: str, *values: object) -> None:
    await conn.execute(
        f"UPDATE operator_requests SET {assignments} WHERE number = %s".encode(), (*values, number)
    )


async def put(conn: AConn, state: str, *, needs_person: bool = True, **columns: Any) -> int:
    """A row whose shown state is ``state``; ``too old`` is a ``queued`` one that is shown as
    ``expired``. Without a person where that state can be reached so."""
    needs_person = needs_person or state in ("waiting", "expired", "rejected", "withdrawn")
    old = state in ("expired", "too old")
    if state == "expired" or (state == "too old" and not needs_person):
        columns = {"asked": "24 hours 1 second", **columns}
    number = await insert(conn, needs_person=needs_person, **columns)
    if needs_person and state not in ("waiting", "expired", "withdrawn"):
        decided = "24 hours 1 second" if old else "0 seconds"
        await update(
            conn,
            number,
            "state = %s, decided_by = %s, decided_at = now() - %s::interval",
            "rejected" if state == "rejected" else "queued",
            PERSON,
            decided,
        )
    if state == "withdrawn":
        await update(conn, number, "state = 'withdrawn'")
    if STORED[state] in ("running", "done", "failed"):
        lease = "-1 second" if state == "lost" else "5 minutes"
        await update(
            conn,
            number,
            "state = 'running', started_at = now(), lease_until = now() + %s::interval",
            lease,
        )
    if state in ("done", "failed"):
        code = "test_failed" if state == "failed" else None
        await update(conn, number, "state = %s, finished_at = now(), failed_code = %s", state, code)
    return number


async def row(conn: AConn, number: int) -> Row:
    """The row as it is stored, to compare."""
    cursor = await conn.execute(
        "SELECT to_jsonb(r) || jsonb_build_object('steps', steps::text) FROM operator_requests r "
        "WHERE number = %s",
        (number,),
    )
    found = await cursor.fetchone()
    assert found is not None
    return dict(found[0])


async def everything(conn: AConn) -> Sequence[tuple[Any, ...]]:
    return await rows(conn, "SELECT to_jsonb(r) FROM operator_requests r ORDER BY number")
