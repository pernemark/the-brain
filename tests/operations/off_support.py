"""Requests that would undo what somebody switches off (M13-38): the rows that a test puts in, since
nobody can confirm one yet, and what became of them. Synthetic data only."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from tests.core.operator_request_support import PERSON, TEST, put, row, rows, update
from tests.operations.support import AConn

ENABLE = {"action": "enable"}
APPROVE = {"action": "approve", "references": ["token"]}
ENDED, LEFT = "ended", "left"
STATE = (
    "SELECT enabled, EXISTS (SELECT 1 FROM source_secret_bindings b WHERE b.source_id = s.id) "
    "FROM sources s WHERE id = %s"
)


@dataclass
class Queue:
    """A queued and a running request for each action, about one source."""

    conn: AConn  # never that of who switches off
    source_id: UUID
    enable: list[int]
    approve: list[int]
    test: list[int]

    async def became(self) -> dict[str, str]:
        """What became of those with each action: all of them ended, or none was touched."""
        found = {}
        for name in ("enable", "approve", "test"):
            states = [await row(self.conn, number) for number in getattr(self, name)]
            over = {each["state"] == "running" and await self._over(each) for each in states}
            assert len(over) == 1, (name, states)
            found[name] = ENDED if over == {True} else LEFT
        return found

    async def _over(self, each: dict[str, Any]) -> bool:
        ((over,),) = await rows(
            self.conn,
            "SELECT lease_until <= now() FROM operator_requests WHERE number = %s",
            each["number"],
        )
        return bool(over)


async def queue(conn: AConn, source_id: UUID, **columns: Any) -> Queue:
    made: dict[str, list[int]] = {}
    for name, step in (("enable", ENABLE), ("approve", APPROVE), ("test", TEST)):
        made[name] = [
            await put(conn, state, steps=[step], source_id=source_id, **columns)
            for state in ("queued", "running")
        ]
    return Queue(conn, source_id, **made)


async def approved(conn: AConn, source_id: UUID) -> None:
    await conn.execute(
        "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
        "VALUES (%s, %s, '{a_token}')",
        (source_id, "0" * 64),
    )


async def off_and_bound(conn: AConn, source_id: UUID) -> tuple[bool, bool]:
    """Whether the source is on, and whether it has an approval."""
    ((on, binding),) = await rows(conn, STATE, source_id)
    return on, binding


@asynccontextmanager
async def held(url: str, *numbers: int) -> AsyncIterator[AConn]:
    """The rows in another transaction, until the block ends."""
    async with await AConn.connect(url, autocommit=True) as conn, conn.transaction():
        for number in numbers:
            await update(conn, number, "lease_until = lease_until")
        yield conn


__all__ = [
    "APPROVE",
    "ENABLE",
    "ENDED",
    "LEFT",
    "PERSON",
    "Queue",
    "approved",
    "held",
    "off_and_bound",
    "queue",
]
