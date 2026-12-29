"""The rig of the M12-13 tests: two sources, a collection to retire and what the hold must keep.

SYNTHETIC FIXTURES. The sources (``hold-src``, ``other-src``), collections (``A``, ``B``, ``A2``),
items, paths, titles and contents are made up. An item of ``A`` carries ``HELD-CANARY-<n>`` in its
external id, path, title and content, any other item ``LIVE-CANARY-<n>``. Real PostgreSQL, the
fake connector and store, through the real ``sync`` and ``reconcile`` handlers. A collection is
retired and reinstated only with ``brain.permissions.collection_states``.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.connector_api import Change, ChangeBatch, Checkpoint, DiscoveredItem, Discovery
from brain.core.principals import Subject
from brain.permissions import collection_states, evaluator, views
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import Rig, make_rig
from tests.core.text_support import Scripted
from tests.permissions.leak.retired_corpus import named_rig
from tests.permissions.support import scope, service, user

FRESHNESS = Freshness(30 * 86_400)
HOLD_SRC = "hold-src"
OTHER_SRC = "other-src"
CONTENT_TABLES = ("asset_changes", "asset_revisions", "permission_evidence", "coverage_items")
WAITING = (
    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
    "WHERE NOT l.granted AND a.datname = current_database() AND a.query ILIKE %s"
)


def ext(key: str, n: int, *, held: bool = True) -> str:
    return f"{key}-{'HELD' if held else 'LIVE'}-CANARY-{n}"


# hold-src's items: two of A (one per group, one public), one of B, one public of B, one loose.
A1, A2_PUBLIC = ext("a1", 1), ext("ap", 2)
NEW = ext("an", 3)
B1, B2 = ext("b1", 4, held=False), ext("bp", 5, held=False)
LOOSE = ext("np", 6, held=False)


class Callless(Scripted):
    """Without ``still_gives``: an item is asked for at once and written before the next is read.
    With the call it waits for its group, and a limit at a later item leaves it unwritten (M12-100
    decision 8)."""

    @property
    def still_gives(self) -> Any:
        raise AttributeError("no such call")


@dataclass
class HoldRig:
    rig: Rig
    connector: Scripted
    other: Rig
    subjects: list[Subject] = field(default_factory=list)

    def __post_init__(self) -> None:
        groups = [self.rig.principal(g) for g in ("g", "h")]
        self.subjects = [
            user("alice", groups[0]),
            user("bob", *groups),
            service("indexer", *groups),
        ]

    # ---- the source ------------------------------------------------------------------------

    def add(self, item: str, collection: str | None, *groups: str) -> None:
        self.rig.backend.add(
            item,
            f"docs/{item}.txt",
            f"content of {item}".encode(),
            principals=[g if g == "public" else self.rig.principal(g) for g in groups or ("g",)],
            collection=collection,
        )

    def edit(self, item: str, text: str = "edited") -> str:
        """New content at the source, with its event; returns the new revision."""
        content = f"{text} {item}".encode()
        self.rig.backend.change(item, content)
        return revision_of(content)

    def move(self, item: str, collection: str | None) -> None:
        """The source now reports ``item`` in ``collection`` (with an event)."""
        self.rig.backend.items[item].collection = collection
        self.edit(item, "moved")

    def relist(self, item: str, collection: str | None) -> None:
        """The source now lists ``item`` in ``collection``: no event, the same path and revision."""
        self.rig.backend.items[item].collection = collection

    def quietly(self, *acts: Callable[[], object]) -> None:
        """Run ``acts`` and drop their events: only a reconcile sees them."""
        before = len(self.rig.backend.events)
        for act in acts:
            act()
        del self.rig.backend.events[before:]

    async def report(self, *changes: Change) -> None:
        """One sync whose batch holds exactly ``changes``."""
        batch = ChangeBatch(list(changes), Checkpoint(str(len(self.rig.backend.events))), True)
        self.connector.script = lambda: batch
        try:
            await self.rig.sync()
        finally:
            self.connector.script = None

    def refuse_listing(self, *items: str) -> None:
        """The guard refuses the listing of ``items`` for the text of their reason."""

        def refused(item: DiscoveredItem) -> DiscoveredItem:
            if item.ref.external_id not in items:
                return item
            copy = dataclasses.replace(item, status="skipped", reason="reason")
            object.__setattr__(copy, "reason", "reason\x00")
            return copy

        def edit(found: Discovery) -> Discovery:
            result = Discovery(found.collections, [])
            object.__setattr__(result, "items", tuple(refused(i) for i in found.items))
            return result

        self.connector.edit_discovery = edit

    def stop_listing(self, collection: str) -> None:
        self.connector.edit_discovery = lambda found: Discovery(
            [c for c in found.collections if c.external_id != collection],
            [i for i in found.items if i.collection_id != collection],
        )

    def reads(self) -> list[str]:
        return [*self.connector.fetched, *self.connector.permission_reads]

    def forget_reads(self) -> None:
        self.connector.fetched.clear()
        self.connector.permission_reads.clear()

    # ---- the operator ----------------------------------------------------------------------

    async def collection(self, name: str) -> collection_states.CollectionState | None:
        async with await self.connect() as conn:
            return await collection_states.find(conn, HOLD_SRC, name)

    async def collection_id(self, name: str) -> UUID:
        state = await self.collection(name)
        assert state is not None
        return state.id

    async def retired_at(self, name: str = "A") -> datetime | None:
        state = await self.collection(name)
        assert state is not None
        return state.retired_at

    async def retire(self, name: str = "A") -> datetime:
        wanted = await self.collection_id(name)
        async with await self.connect() as conn:
            stored = await collection_states.retire(conn, wanted)
        assert stored is not None
        return stored

    async def reinstate(self, name: str = "A") -> None:
        wanted = await self.collection_id(name)
        async with await self.connect() as conn:
            assert await collection_states.reinstate(conn, wanted) is True

    async def connect(self) -> psycopg.AsyncConnection[Any]:
        return await psycopg.AsyncConnection.connect(self.rig.url, autocommit=True)

    # ---- the catalog -----------------------------------------------------------------------

    async def exists(self, item: str) -> bool:
        return bool(await self._assets(item))

    async def _assets(self, item: str) -> list[tuple[Any, ...]]:
        return await self.rig.rows(
            "SELECT id, collection_id, deleted_at IS NOT NULL FROM assets "
            "WHERE source_id = %s AND external_id = %s",
            self.rig.source_id,
            item,
        )

    async def stored_in(self, item: str) -> UUID | None:
        [(_, collection, _)] = await self._assets(item)
        return None if collection is None else UUID(str(collection))

    async def deleted(self, item: str) -> bool:
        [(_, _, deleted)] = await self._assets(item)
        return bool(deleted)

    async def contents(
        self, items: Iterable[str], tables: Iterable[str] = ("assets", *CONTENT_TABLES)
    ) -> dict[str, list[str]]:
        """Every row the tables hold for ``items``, as JSON, sorted."""
        found = {}
        for table in tables:
            key = "id" if table == "assets" else "asset_id"
            rows = await self.rig.rows(
                f"SELECT row_to_json(t)::text FROM {table} t JOIN assets a ON a.id = t.{key} "
                "WHERE a.source_id = %s AND a.external_id = ANY(%s)",
                self.rig.source_id,
                list(items),
            )
            found[table] = sorted(row[0] for row in rows)
        return found

    async def collections(self) -> set[tuple[UUID, str]]:
        return {
            (row[0], row[1])
            for row in await self.rig.rows(
                "SELECT id, external_id FROM collections WHERE source_id = %s", self.rig.source_id
            )
        }

    async def counts(self) -> dict[str, Any]:
        """The counts of the last run, which succeeded."""
        _, status, counts = (await self.rig.runs())[-1]
        assert status == "succeeded"
        return counts

    async def seen_by(self, item: str) -> list[str]:
        """The subjects that see ``item``, by ``decide``, ``visible`` and ``views.get_asset``, which
        must agree."""
        [(asset_id, _, _)] = await self._assets(item)
        seen = []
        async with await self.connect() as conn:
            for subject in self.subjects:
                within = scope(self.rig.source_id, principals=subject)
                decided = await evaluator.decide(
                    conn, subject, within, asset_id, freshness=FRESHNESS
                )
                shown = await evaluator.visible(
                    conn, subject, within, [asset_id], freshness=FRESHNESS
                )
                view = await views.get_asset(conn, subject, within, asset_id, freshness=FRESHNESS)
                assert decided.visible == (asset_id in shown) == (view is not None)
                if decided.visible:
                    seen.append(subject.identity)
        return seen

    async def wait_for_blocked(self, text: str) -> None:
        """Until a statement holding ``text`` waits for a lock (``pg_locks``), at most 10 s."""

        async def poll() -> None:
            while not await self.rig.one(WAITING, f"%{text}%"):
                await asyncio.sleep(0.02)

        await asyncio.wait_for(poll(), 10)


@asynccontextmanager
async def hold_rig(url: str, connector_cls: type[Scripted] = Scripted) -> AsyncIterator[HoldRig]:
    async with (
        make_rig(url, connector_cls=connector_cls) as base,
        make_rig(url, connector_cls=Scripted) as other_base,
    ):
        rig = await named_rig(base, HOLD_SRC)
        connector = rig.connector
        assert isinstance(connector, Scripted)
        made = HoldRig(rig, connector, await named_rig(other_base, OTHER_SRC))
        for name in ("A", "B"):
            rig.backend.collection(name, f"Collection {name}")
        made.add(A1, "A", "g")
        made.add(A2_PUBLIC, "A", "public")
        made.add(B1, "B", "g")
        made.add(B2, "B", "public")
        made.add(LOOSE, None, "public")
        # The same collection id at another source: retiring hold-src's A leaves it alone.
        made.other.backend.collection("A", "Collection A")
        made.other.backend.add(
            "o1-LIVE-CANARY-7", "docs/o1.txt", b"o1", principals=["public"], collection="A"
        )
        await rig.sync()
        await made.other.sync()
        for item in (A1, A2_PUBLIC, B1, B2, LOOSE):
            assert await made.seen_by(item) == ["alice", "bob", "indexer"]
        made.forget_reads()
        yield made
