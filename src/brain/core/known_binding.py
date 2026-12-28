"""The engine's binding of the known-items view to one connector call (``docs/work/M04-15.md``).

Engine only: not re-exported by ``connector_api``, and a connector never reaches it (architecture
rule ``known-construct``). Every connector call gets a ``Source`` whose view reads only while the
call runs, then is closed: a connector that keeps the view and reads it later gets
``KnownItemsUnavailable``. Reads are one at a time.

* In a sync (:func:`in_batch`), each read runs in its own savepoint of the batch connection, under
  the batch's checkpoint lock, so it sees what earlier batches committed and, in ``permissions``,
  what this batch wrote so far. A failed read is rolled back to the savepoint and never aborts the
  batch transaction. No second pool connection is taken.
* With no connection held (:func:`own_connection`, reconcile), each read takes a connection, runs a
  short ``READ COMMITTED`` read-only transaction and releases it before it returns.

Any error of a read is ``KnownItemsUnavailable``, with fixed text: the view fails closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import known
from brain.core.connector_api import (
    CheckedConnector,
    Checkpoint,
    FetchedItem,
    ItemRef,
    KnownItem,
    KnownItems,
    KnownItemsUnavailable,
    PermissionEvidence,
    Source,
)
from brain.core.connector_evidence_check import CheckedEvidence
from brain.core.connector_refusals import CheckedBatch, CheckedDiscovery
from brain.core.content_ledger import ConnectionProvider

OpenRead = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]

_READ_ONLY = b"SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY"


def in_batch(conn: psycopg.AsyncConnection[Any]) -> OpenRead:
    """Reads in a savepoint of the caller's open transaction."""

    @asynccontextmanager
    async def opened() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with conn.transaction():
            yield conn

    return opened


def own_connection(connect: ConnectionProvider) -> OpenRead:
    """Each read in a short read-only transaction on a connection of its own."""

    @asynccontextmanager
    async def opened() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with connect() as conn, conn.transaction():
            await conn.execute(_READ_ONLY)
            yield conn

    return opened


class _Reader:
    """The reader of one call's view: serialised, and closed when the call ends."""

    def __init__(self, source_id: UUID, open_read: OpenRead) -> None:
        self._source_id = source_id
        self._open = open_read
        self._lock = asyncio.Lock()
        self._closed = False

    async def _read[T](self, query: Callable[[psycopg.AsyncConnection[Any]], Awaitable[T]]) -> T:
        async with self._lock:
            if self._closed:
                raise KnownItemsUnavailable()
            try:
                async with self._open() as conn:
                    return await query(conn)
            except Exception:
                raise KnownItemsUnavailable() from None

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        return await self._read(lambda conn: known.lookup(conn, self._source_id, external_ids))

    async def live_after(self, after: str | None, limit: int) -> tuple[KnownItem, ...]:
        return await self._read(lambda conn: known.live_after(conn, self._source_id, after, limit))

    async def close(self) -> None:
        """Refuse every later read, and wait for one in flight."""
        self._closed = True
        async with self._lock:
            pass


@asynccontextmanager
async def viewing(source: Source, open_read: OpenRead) -> AsyncIterator[Source]:
    """``source`` with a view that reads through ``open_read`` until the block ends."""
    reader = _Reader(source.id, open_read)
    try:
        yield replace(source, known=KnownItems(source.id, reader))
    finally:
        await reader.close()


class BoundConnector:
    """A checked connector whose every call gets a ``Source`` with a view for that call only."""

    def __init__(self, connector: CheckedConnector, open_read: OpenRead) -> None:
        self._connector = connector
        self._open = open_read

    async def discover(self, source: Source) -> CheckedDiscovery:
        async with viewing(source, self._open) as bound:
            return await self._connector.discover(bound)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> CheckedBatch:
        async with viewing(source, self._open) as bound:
            return await self._connector.changes(bound, checkpoint)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        async with viewing(source, self._open) as bound:
            return await self._connector.fetch(bound, item_ref)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        async with viewing(source, self._open) as bound:
            return await self._connector.permissions(bound, item_ref)

    @property
    def answers_groups(self) -> bool:
        return self._connector.answers_groups

    @property
    def answers_still_gives(self) -> bool:
        return self._connector.answers_still_gives

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        async with viewing(source, self._open) as bound:
            return await self._connector.still_gives(bound, refs)

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> CheckedEvidence:
        async with viewing(source, self._open) as bound:
            return await self._connector.permissions_of(bound, refs)
