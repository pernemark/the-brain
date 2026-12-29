"""A rig for the sync and reconcile tests: real PostgreSQL, the fake connector and store.

Synthetic data only. Each rig registers the fake connector under a type of its own (the registry is
process-wide) and has its own database, so no test sees another's sources, jobs or assets. The clock
is the platform clock: strictly increasing, an hour behind the wall clock (``evidence.record``
refuses a ``read_at`` in the future of the real clock), and the fake connector reads it too.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.core import connector_api, ingest
from brain.core.catalog import sources
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    Source,
)
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.fake_content_store import FakeContentStore
from tests.permissions.support import scope, user

AConn = psycopg.AsyncConnection[Any]
Hook = Callable[..., Awaitable[None]]
_numbers = itertools.count(1)


class StepClock:
    """Strictly increasing, an hour behind the wall clock; exactly a UTC ``datetime``. Only ``set``
    steps it back."""

    def __init__(self) -> None:
        self._now = datetime.now(UTC) - timedelta(hours=1)

    def __call__(self) -> datetime:
        self._now += timedelta(milliseconds=1)
        return self._now

    def set(self, at: datetime) -> None:
        """The next reading is exactly ``at``, also when that is before the last one (M12-28)."""
        self._now = at.astimezone(UTC) - timedelta(milliseconds=1)


class HookedConnector(FakeConnector):
    """The fake connector with recorded calls and awaitable hooks, to pause a run in a test."""

    def __init__(self, backend: FakeBackend, **kwargs: Any) -> None:
        super().__init__(backend, **kwargs)
        self.checkpoints: list[str | None] = []
        self.fetched: list[str] = []
        self.permission_reads: list[str] = []
        self.hooks: dict[str, Hook] = {}
        self.fail_changes: Exception | None = None
        self.fail_fetch: dict[str, Exception] = {}
        self.fail_permissions: dict[str, Exception] = {}
        self.read_at: dict[str, datetime] = {}
        self.chosen_is_one_read = True  # False: a read with a time of ``read_at`` is made twice
        self.media_type: str | None = None
        self.without_revision: set[str] = set()  # discover lists these without a source revision
        self.lagging: dict[str, bytes] = {}  # fetch returns this older content (a lagging source)

    async def _hook(self, name: str, *args: Any) -> None:
        hook = self.hooks.get(name)
        if hook is not None:
            await hook(*args)

    async def discover(self, source: Source) -> Any:
        await self._hook("discover")
        result = await super().discover(source)
        if self.without_revision:
            items = [
                DiscoveredItem(
                    ItemRef(item.ref.external_id, item.ref.path, None),
                    item.collection_id,
                    item.status,
                    item.reason,
                )
                if item.ref.external_id in self.without_revision
                else item
                for item in result.items
            ]
            result = Discovery(result.collections, items)
        await self._hook("discovered")
        return result

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self.checkpoints.append(None if checkpoint is None else checkpoint.value)
        await self._hook("changes", checkpoint)
        if self.fail_changes is not None:
            raise self.fail_changes
        return await super().changes(source, checkpoint)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        self.fetched.append(item_ref.external_id)
        await self._hook("fetch", item_ref.external_id)
        if item_ref.external_id in self.fail_fetch:
            raise self.fail_fetch[item_ref.external_id]
        ext = item_ref.external_id
        held = self.backend.items.get(ext)
        if ext in self.lagging and held is not None:
            current, held.content = held.content, self.lagging[ext]
            try:
                item = await super().fetch(source, item_ref)
            finally:
                held.content = current
        else:
            item = await super().fetch(source, item_ref)
        if self.media_type is not None:
            item = replace(item, media_type=self.media_type)
        return item

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        ext = item_ref.external_id
        self.permission_reads.append(ext)
        await self._hook("permissions", ext)
        if ext in self.fail_permissions:
            raise self.fail_permissions[ext]
        found = await super().permissions(source, item_ref)
        if ext in self.read_at:
            # A time the test chose stands for one read of that time: two reads in a row would
            # take one from before for a kept answer (M12-104).
            found = PermissionEvidence(
                found.principal_strings(), self.read_at[ext], at_one_moment=self.chosen_is_one_read
            )
        await self._hook("permissions_read", ext)
        return found


class Pause:
    """A one-shot gate: the first call stops until ``release``; later calls pass."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self._go = asyncio.Event()
        self._used = False

    async def __call__(self, *args: Any) -> None:
        if self._used:
            return
        self._used = True
        self.reached.set()
        await self._go.wait()

    def release(self) -> None:
        self._go.set()


def make_job(kind: str, source_id: UUID, key: str | None = None) -> Job:
    now = datetime.now(UTC)
    return Job(
        uuid4(),
        kind,
        {"source_id": str(source_id)},
        key or f"{kind}:{source_id}:{uuid4()}",
        "running",
        1,
        5,
        now,
        "test",
        now,
        None,
        now,
        now,
    )


@dataclass
class Rig:
    url: str
    settings: Settings
    pool: AsyncConnectionPool[AConn]
    store: FakeContentStore
    backend: FakeBackend
    connector: HookedConnector
    clock: StepClock
    connector_type: str
    source_id: UUID
    env: Env
    extra: list[AConn] = field(default_factory=list)

    def principal(self, name: str) -> str:
        return f"{self.connector_type}:group/{name}"

    def add(self, ext: str, content: bytes = b"one", *groups: str, path: str | None = None) -> None:
        self.backend.add(
            ext,
            path or f"docs/{ext}.txt",
            content,
            principals=[self.principal(g) for g in (groups or ("g",))],
        )

    async def sync(self, key: str | None = None) -> None:
        await ingest.sync(self.env, make_job("sync", self.source_id, key))

    async def reconcile(self, key: str | None = None) -> None:
        from brain.core import reconcile

        await reconcile.reconcile(self.env, make_job("reconcile", self.source_id, key))

    async def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(query.encode(), params)
            if cursor.description is None:
                return []
            return [tuple(row) for row in await cursor.fetchall()]

    async def one(self, query: str, *params: Any) -> Any:
        found = await self.rows(query, *params)
        assert len(found) == 1, found
        return found[0][0] if len(found[0]) == 1 else found[0]

    async def asset(self, ext: str) -> tuple[Any, ...]:
        """(id, path, deleted?, current_revision_id, current_evidence_id) of the asset."""
        found = await self.rows(
            "SELECT id, path, deleted_at IS NOT NULL, current_revision_id, current_evidence_id "
            "FROM assets WHERE source_id = %s AND external_id = %s",
            self.source_id,
            ext,
        )
        assert len(found) == 1, "no such asset"
        return found[0]

    async def changes(self, ext: str, kind: str | None = None) -> list[tuple[str, str]]:
        """(kind, change_key) of the asset's change log, oldest first."""
        return [
            (row[0], row[1])
            for row in await self.rows(
                "SELECT c.kind, c.change_key FROM asset_changes c "
                "JOIN assets a ON a.id = c.asset_id WHERE a.source_id = %s "
                "AND a.external_id = %s AND (%s::text IS NULL OR c.kind = %s) "
                "ORDER BY c.seq",
                self.source_id,
                ext,
                kind,
                kind,
            )
        ]

    async def revisions(self, ext: str) -> list[tuple[str, str, str | None]]:
        """(source_revision, crawl_status, reason) of every revision of the asset."""
        return [
            (row[0], row[1], row[2])
            for row in await self.rows(
                "SELECT r.source_revision, r.crawl_status, r.reason FROM asset_revisions r "
                "JOIN assets a ON a.id = r.asset_id WHERE a.source_id = %s AND a.external_id = %s "
                "ORDER BY r.fetched_at, r.id",
                self.source_id,
                ext,
            )
        ]

    async def current_revision(self, ext: str) -> tuple[str, str]:
        found = await self.rows(
            "SELECT r.source_revision, r.crawl_status FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND a.external_id = %s",
            self.source_id,
            ext,
        )
        assert found, "the asset has no current revision"
        return (found[0][0], found[0][1])

    async def evidence_rows(self, ext: str) -> list[tuple[str, list[str], datetime]]:
        """(status, principals, read_at) of every evidence row, oldest first."""
        return [
            (row[0], list(row[1]), row[2])
            for row in await self.rows(
                "SELECT e.status, e.principals, e.read_at FROM permission_evidence e "
                "JOIN assets a ON a.id = e.asset_id WHERE a.source_id = %s AND a.external_id = %s "
                "ORDER BY e.read_at, e.recorded_at",
                self.source_id,
                ext,
            )
        ]

    async def current_evidence(self, ext: str) -> tuple[str, list[str]]:
        found = await self.rows(
            "SELECT e.status, e.principals FROM assets a "
            "JOIN permission_evidence e ON e.id = a.current_evidence_id "
            "WHERE a.source_id = %s AND a.external_id = %s",
            self.source_id,
            ext,
        )
        assert found, "the asset has no current evidence"
        return (found[0][0], list(found[0][1]))

    async def checkpoint(self) -> str | None:
        found = await self.rows(
            "SELECT checkpoint FROM sync_checkpoints WHERE source_id = %s", self.source_id
        )
        return None if not found or found[0][0] is None else str(found[0][0])

    async def runs(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [
            (row[0], row[1], row[2])
            for row in await self.rows(
                "SELECT kind, status, counts FROM sync_runs WHERE source_id = %s "
                "ORDER BY started_at, id",
                self.source_id,
            )
        ]

    async def sees(self, ext: str, group: str = "g") -> bool:
        """Whether a subject holding ``group`` may see the asset (``brain.permissions``)."""
        asset_id = (await self.asset(ext))[0]
        subject = user("alice", self.principal(group))
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            decision = await evaluator.decide(
                conn,
                subject,
                scope(self.source_id, principals=subject),
                asset_id,
                freshness=Freshness(30 * 86_400),
            )
        return decision.visible


@asynccontextmanager
async def make_rig(
    url: str,
    *,
    pool_max: int = 8,
    connector_cls: type[HookedConnector] = HookedConnector,
    page_size: int = 100,
    **settings: Any,
) -> AsyncIterator[Rig]:
    number = next(_numbers)
    connector_type = f"fk{number}"
    backend = FakeBackend()
    clock = StepClock()
    connector = connector_cls(
        backend,
        connector_type=connector_type,
        principal_namespaces=frozenset({connector_type}),
        page_size=page_size,
        clock=clock,
    )
    connector_api.register(connector_type, lambda: connector)
    pool: AsyncConnectionPool[AConn] = AsyncConnectionPool(
        url, min_size=1, max_size=pool_max, timeout=10, open=False
    )
    await pool.open(wait=True)
    try:
        values = {"database_pool_max": pool_max} | settings
        configured = Settings.model_validate(values)
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            created = await sources.upsert(
                conn,
                name=f"rig-{number}",
                connector_type=connector_type,
                schedule="*/5 * * * *",
                reconcile_schedule="0 3 * * *",
            )
        store = FakeContentStore(pool.connection)
        env = Env(configured, pool.connection, store, clock)
        yield Rig(
            url,
            configured,
            pool,
            store,
            backend,
            connector,
            clock,
            connector_type,
            created.id,
            env,
        )
    finally:
        await pool.close()


async def never() -> None:
    await asyncio.Event().wait()


async def reconcile_between(
    rig: Rig, hook: str, between: Callable[[], Awaitable[None]], key: str | None = None
) -> None:
    """Run a reconcile, stop it at the connector's ``hook`` (the first call), run ``between``
    while it waits, then let it finish. The hook is removed before ``between`` runs, so syncs
    started there do not stop."""
    pause = Pause()
    rig.connector.hooks[hook] = pause
    task = asyncio.create_task(rig.reconcile(key))
    reached = asyncio.create_task(pause.reached.wait())
    done, _ = await asyncio.wait({task, reached}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
    assert reached in done, "the reconcile ended before it reached the hook"
    del rig.connector.hooks[hook]
    try:
        await between()
    finally:
        pause.release()
    await asyncio.wait_for(task, 20)
