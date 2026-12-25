"""A source whose settings no person has confirmed, as a client leaves it (M13-28). Until M13-17 no
code sets the mark, so a test inserts the row; "the client's edit" is ``onboard.update`` as no
person's act, over a connection of the test. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.config import Settings
from brain.core.catalog import source_confirmation
from brain.operations import onboard, onboard_source
from brain.operations.onboard_definition import Definition
from tests.operations.support import AConn

WAIT = 30


async def insert(
    conn: AConn,
    name: str,
    connector_type: str,
    config: dict[str, Any],
    *,
    source_id: UUID | None = None,
    schedule: str | None = None,
    enabled: bool = False,
    unconfirmed: bool = True,
) -> UUID:
    found = source_id or uuid4()
    await conn.execute(
        "INSERT INTO sources (id, connector_type, name, config, schedule, enabled, unconfirmed) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (found, connector_type, name, json.dumps(config), schedule, enabled, unconfirmed),
    )
    return found


async def marked(conn: AConn, source_id: UUID) -> bool:
    cursor = await conn.execute("SELECT unconfirmed FROM sources WHERE id = %s", (source_id,))
    ((mark,),) = await cursor.fetchall()
    return bool(mark)


async def client_edit(
    conn: AConn,
    source_id: UUID,
    config: dict[str, Any],
    settings: Settings,
    *,
    schedule: str | None = None,
) -> None:
    """The client writes other settings into the draft."""
    cursor = await conn.execute(
        "SELECT name, connector_type FROM sources WHERE id = %s", (source_id,)
    )
    ((name, connector_type),) = await cursor.fetchall()
    definition = Definition(name, connector_type, config, schedule, None)
    await onboard.update(conn, source_id, definition, settings, [connector_type], person=False)


async def until_a_lock(conn: AConn) -> None:
    """A session of this database waits for a lock."""
    query = (
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND datname = current_database()"
    )
    async with asyncio.timeout(WAIT):
        while (await (await conn.execute(query.encode())).fetchall())[0][0] == 0:
            await asyncio.sleep(0.01)


@asynccontextmanager
async def second_session(url: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        yield conn


class Held:
    """The first call of ``module.name`` stops after it has run, until :meth:`release`. It may run
    in the event loop of another thread, as a command does."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        module: Any = source_confirmation,
        name: str = "confirm",
    ) -> None:
        self.reached = False
        self.go = False
        real: Callable[..., Awaitable[Any]] = getattr(module, name)

        async def holding(*args: Any, **kwargs: Any) -> Any:
            found = await real(*args, **kwargs)
            if not self.reached:
                self.reached = True
                await self._until(lambda: self.go)
            return found

        monkeypatch.setattr(module, name, holding)

    @staticmethod
    async def _until(condition: Callable[[], bool]) -> None:
        async with asyncio.timeout(WAIT):
            while not condition():
                await asyncio.sleep(0.01)

    async def wait(self, act: asyncio.Future[Any]) -> None:
        """Until the act stands at its place, with its row lock."""
        await self._until(lambda: self.reached or act.done())
        assert self.reached, act.result()

    def release(self) -> None:
        self.go = True


def at_the_load(monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[object]]) -> None:
    """Commit ``change`` once, directly before the dry run loads its row."""
    real, todo = onboard_source.load, [change]

    async def loads(*args: Any) -> Any:
        if todo:
            await todo.pop()()
        return await real(*args)

    monkeypatch.setattr("brain.operations.dry_run.load", loads)
