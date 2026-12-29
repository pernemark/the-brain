"""The commands that switch off end the requests that would undo it (``docs/work/M13-38.md``
criterion 2, and 5 for a held row): processes of their own as ``brain_operator``, on real
PostgreSQL. What became of a source, an identity and a request is read back from their rows over a
connection of the test's own. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest

from brain.worker.onboard import NOT_ENDED_TEXT
from tests.core.operator_request_support import ASKER, PERSON, AConn, insert
from tests.operations.off_support import ENDED, LEFT, approved, held, off_and_bound, queue
from tests.worker.test_onboard_disable import DIGITS, Station, station

__all__ = ["station"]  # the fixture

ONBOARD = "brain.worker.onboard"
IDENTITY = "brain.operations.operator_identity"


def with_rows[T](station: Station, work: Callable[[AConn], Awaitable[T]]) -> T:
    async def run() -> T:
        async with await AConn.connect(station.url, autocommit=True) as conn:
            return await work(conn)

    return asyncio.run(run())


def said(found: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    """The records about requests, without their time."""
    records = [json.loads(line) for line in found.stderr.splitlines() if line.startswith("{")]
    return [
        {key: record[key] for key in ("msg", "why", "source_id", "count") if key in record}
        for record in records
        if "operator requests" in record["msg"]
    ]


@pytest.mark.parametrize("state", ["on", "off", "draft", "not readable"])
@pytest.mark.parametrize("command", ["disable", "unbind"])
def test_a_source(station: Station, command: str, state: str) -> None:
    config = f'{{"n": {DIGITS}}}' if state == "not readable" else "{}"
    source_id = station.add(
        config=config, enabled=state in ("on", "not readable"), unconfirmed=state == "draft"
    )
    bound = state != "off" or command == "disable"  # an ``unbind`` without an approval too

    async def before(conn: AConn) -> None:
        if bound:
            await approved(conn, source_id)

    with_rows(station, before)
    mine = with_rows(station, lambda conn: queue(conn, source_id))
    first = station.run("-m", ONBOARD, command, "wiki")
    second = station.run("-m", ONBOARD, command, "wiki")

    async def after(conn: AConn) -> tuple[tuple[bool, bool], dict[str, str]]:
        mine.conn = conn
        return await off_and_bound(conn, source_id), await mine.became()

    (on, binding), became = with_rows(station, after)
    assert (first.returncode, second.returncode) == (0, 0), first
    if command == "disable":
        assert (on, became) == (False, {"enable": ENDED, "approve": LEFT, "test": LEFT})
        changed = state in ("on", "not readable")
        assert first.stdout.endswith(f"changed: {str(changed).lower()}\n")
    else:
        assert (binding, became) == (False, {"enable": LEFT, "approve": ENDED, "test": LEFT})
        assert first.stdout == f"name: wiki\nexisted: {str(bound).lower()}\n"
    why = "enable" if command == "disable" else "approve"
    record = {"msg": "operator requests ended", "why": why, "source_id": str(source_id)}
    assert (said(first), said(second)) == ([{**record, "count": 2}], [])


@pytest.mark.parametrize("state", ["on", "off", "unknown"])
def test_an_identity(station: Station, state: str) -> None:
    if state != "unknown":
        station.sql(
            "INSERT INTO service_identities (name, enabled) VALUES (%s, %s)", ASKER, state == "on"
        )
    number = with_rows(
        station, lambda conn: insert(conn, asked_by=ASKER, needs_person=False, performer="runner")
    )
    found = station.run("-m", IDENTITY, "disable", ASKER)
    ended = "SELECT state, lease_until <= now() FROM operator_requests WHERE number = %s"
    assert station.sql(ended, number) == [("running", True)]
    assert station.sql("SELECT 1 FROM service_identities WHERE enabled") == []
    assert found.returncode == (3 if state == "unknown" else 0), found
    assert said(found) == [{"msg": "operator requests ended", "why": "identity", "count": 1}]


@pytest.mark.parametrize("command", ["disable", "unbind", "identity"])
def test_a_request_that_is_held(station: Station, command: str) -> None:
    """It is off while the row is still held, and the process says 1. Mutation: 4 for that."""
    source_id = station.add()
    station.sql("INSERT INTO service_identities (name) VALUES (%s)", PERSON)
    argv = (
        ("-m", IDENTITY, "disable", PERSON)
        if command == "identity"
        else ("-m", ONBOARD, command, "wiki")
    )

    async def scene(conn: AConn) -> tuple[subprocess.CompletedProcess[str], bool]:
        await approved(conn, source_id)
        mine = await queue(conn, source_id)
        numbers = {"disable": mine.enable, "unbind": mine.approve, "identity": mine.test}
        async with held(station.url, numbers[command][0]):
            found = await asyncio.to_thread(station.run, *argv)
            return found, await on(conn, source_id)

    async def on(conn: AConn, source_id: UUID) -> bool:
        if command == "identity":
            cursor = await conn.execute("SELECT enabled FROM service_identities")
            ((enabled,),) = await cursor.fetchall()
            return bool(enabled)
        return (await off_and_bound(conn, source_id))[command == "unbind"]

    found, still = with_rows(station, scene)
    assert still is False
    assert found.returncode == 1, found
    words = "Not known to be off: a request that goes on can switch it on again."
    assert (words if command == "identity" else NOT_ENDED_TEXT) in found.stderr
    again = station.run(*argv)
    assert again.returncode == 0, again
    assert [each["count"] for each in said(again)] == [6 if command == "identity" else 2]
