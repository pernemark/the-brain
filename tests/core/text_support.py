"""A rig whose connector returns scripted results, for the connector-text tests (M02-15).

Real PostgreSQL through ``tests.core.engine_support``; the fake connector and store. Synthetic data
only: every refused value holds the canary ``LEAK-CANARY-TEXT``, which no row and no log record
may hold afterwards.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Discovery,
    FetchedItem,
    ItemRef,
    Source,
)
from tests.core.engine_support import HookedConnector, Rig, make_rig

CANARY = "LEAK-CANARY-TEXT"
NUL = f"{CANARY}\x00"
SURROGATE = f"{CANARY}{chr(0xD800)}"
OUTCOMES = (
    "added",
    "changed",
    "renamed",
    "deleted",
    "restored",
    "ignored",
    "replayed",
    "failed",
    "refused",
)
TABLES = (
    "assets",
    "asset_changes",
    "asset_revisions",
    "collections",
    "permission_evidence",
    "coverage_items",
    "sync_runs",
    "sync_checkpoints",
    "jobs",
)


def over(bound: int) -> str:
    """The canary, padded to one byte over ``bound``."""
    return CANARY + "a" * (bound + 1 - len(CANARY))


class Scripted(HookedConnector):
    """``changes`` returns ``script()`` when set; ``discover`` and ``fetch`` results pass through
    ``edit_discovery`` and ``edit_fetched`` when set."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.script: Callable[[], ChangeBatch] | None = None
        self.edit_discovery: Callable[[Discovery], Discovery] | None = None
        self.edit_fetched: Callable[[FetchedItem], FetchedItem] | None = None

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        if self.script is not None:
            return self.script()
        return await super().changes(source, checkpoint)

    async def discover(self, source: Source) -> Any:
        found = await super().discover(source)
        return found if self.edit_discovery is None else self.edit_discovery(found)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        return item if self.edit_fetched is None else self.edit_fetched(item)


@asynccontextmanager
async def scripted_rig(url: str) -> AsyncIterator[tuple[Rig, Scripted]]:
    async with make_rig(url, connector_cls=Scripted) as rig:
        connector = rig.connector
        assert isinstance(connector, Scripted)
        yield rig, connector


def outcomes(counts: dict[str, Any]) -> int:
    """The per-entry outcomes of a run: each entry the connector returned is counted once."""
    return sum(int(counts.get(name, 0)) for name in OUTCOMES)


async def no_canary_in_any_row(rig: Rig) -> None:
    for table in TABLES:
        rows = await rig.rows(f"SELECT row_to_json(t)::text FROM {table} t")
        assert not any(CANARY in row[0] for row in rows), table
