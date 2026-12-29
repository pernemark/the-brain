"""Helpers of the known-items view tests (M04-15). Synthetic data only."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import psycopg

from brain.core import known_binding
from brain.core.connector_api import (
    MAX_KNOWN_PAGE,
    ChangeBatch,
    Checkpoint,
    KnownItem,
    PermissionEvidence,
    Source,
)
from brain.core.content_ledger import ConnectionProvider
from brain.testing.fake_connector import FakeBackend, make_source
from brain.testing.fake_content_store import FakeContentStore
from tests.core.engine_support import HookedConnector, Rig


async def view_of(rig: Rig) -> dict[str, KnownItem]:
    """Every item the engine's view holds for the rig's source (on a connection of its own)."""
    source = make_source(source_id=rig.source_id)
    ids = [
        row[0]
        for row in await rig.rows(
            "SELECT external_id FROM assets WHERE source_id = %s", rig.source_id
        )
    ]
    async with known_binding.viewing(
        source, known_binding.own_connection(rig.pool.connection)
    ) as bound:
        return dict(await bound.known.lookup(ids))


async def live_ids(source: Source) -> list[str]:
    found: list[str] = []
    after: str | None = None
    while page := await source.known.live_after(after, MAX_KNOWN_PAGE):
        found += [item.external_id for item in page]
        after = page[-1].external_id
    return found


class Known(HookedConnector):
    """The hooked fake with the known-items mode on, recording what each call's view shows."""

    def __init__(self, backend: FakeBackend, **kwargs: Any) -> None:
        super().__init__(backend, use_known=True, **kwargs)
        self.seen_by_changes: list[list[str]] = []
        self.views: list[Source] = []
        self.in_permissions: Callable[[Source, str], Any] | None = None

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self.views.append(source)
        batch = await super().changes(source, checkpoint)
        if source.known.available:
            self.seen_by_changes.append(await live_ids(source))
        return batch

    async def permissions(self, source: Source, item_ref: Any) -> PermissionEvidence:
        if self.in_permissions is not None:
            await self.in_permissions(source, item_ref.external_id)
        return await super().permissions(source, item_ref)


class KnownCallless(Known):
    """Without ``still_gives``: an item is written before the next one's permissions are read. With
    the call it waits for its group (``docs/work/M12-100.md`` decision 3)."""

    @property
    def still_gives(self) -> Any:
        raise AttributeError("no such call")


class Counting:
    """Counts the pool connections held at once and the connections taken."""

    def __init__(self, connect: ConnectionProvider) -> None:
        self._connect = connect
        self.held = 0
        self.most = 0
        self.taken = 0

    def __call__(self) -> Any:
        @asynccontextmanager
        async def counted() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
            async with self._connect() as conn:
                self.held += 1
                self.taken += 1
                self.most = max(self.most, self.held)
                try:
                    yield conn
                finally:
                    self.held -= 1

        return counted()

    def install(self, rig: Rig) -> None:
        rig.env = replace(rig.env, connect=self, store=FakeContentStore(self))
