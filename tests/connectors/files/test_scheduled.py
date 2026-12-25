"""Scheduled sync and reconcile of a ``files`` source through the real composition
(``docs/work/M04-8.md`` criterion 8).

``composition.run`` with real PostgreSQL (a database of the test's own) and the real object store
(``S3ContentStore`` on the ``BRAIN_TEST_S3_*`` store); nothing is enqueued by hand. The scheduler
fires on the engine's clock, which the test holds still and moves a minute at a time: the sync
schedule is every minute, so each move makes one sync due; the reconcile schedule is a daily time,
and the test makes one reconcile due by setting that time to the clock's current minute (whose
sync already ran). At the first moment both are due. ``files`` is registered through
``composition.run`` into a test-local registry (the process-wide one is not touched), with a
factory whose connector fails one ``fetch`` on request.

Every assertion reads the catalog (``brain.core.catalog``) and the permission decision
(``brain.permissions.views``); the one exception is the content hash of a revision, read to fetch
its bytes back from the store. Synthetic tree only; the principal host is under ``.test``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.config import Settings
from brain.connectors.files import connector, sweep
from brain.connectors.files.connector import FileShareConnector
from brain.core import connector_api, job_types
from brain.core.catalog import snapshot, sources
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import (
    ConnectorError,
    FetchedItem,
    ItemRef,
    KnownItem,
    KnownItems,
    Source,
)
from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.core.principals import Subject, parse_principal
from brain.core.s3_content_store import S3ContentStore
from brain.permissions import views
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.testing import services
from brain.testing.postgres import temporary_database
from brain.worker import composition
from tests.connectors.files.support import BASE_URL, file_id, umask_zero, write
from tests.core.content_store_support import S3Backdoor, new_bucket_name, provider
from tests.worker.support import settings_for, store_secrets, until

pytestmark = pytest.mark.anyio
HOST = "scheduled.test"
BOUND = 60.0  # seconds for one scheduled job
FRESHNESS = Freshness(30 * 86_400)
AConn = psycopg.AsyncConnection[Any]


class _SyntheticFailure(ConnectorError):
    """The test's own fetch failure (fixed text)."""


@dataclass
class Cost:
    """The sweep's ``live_after`` pages and time, per sweep page call."""

    pages: list[int] = field(default_factory=list)
    seconds: list[float] = field(default_factory=list)


class _Counted(KnownItems):
    """A known-items view that counts ``live_after`` pages."""

    def __init__(self, known: KnownItems, cost: Cost) -> None:
        super().__init__()
        self._known, self._cost = known, cost

    async def lookup(self, external_ids: Any) -> Any:
        return await self._known.lookup(external_ids)

    async def live_after(self, after: str | None, limit: int) -> tuple[KnownItem, ...]:
        self._cost.pages[-1] += 1
        result: tuple[KnownItem, ...] = await self._known.live_after(after, limit)
        return result


class Clock:
    """The engine's clock: a whole minute a day ago plus ``minute`` minutes and five seconds,
    strictly increasing by a microsecond a call. Exactly a UTC ``datetime``."""

    def __init__(self) -> None:
        start = datetime.now(UTC) - timedelta(days=1)
        self._base = start.replace(minute=0, second=5, microsecond=0)
        self.minute = 0
        self._ticks = 0

    def __call__(self) -> datetime:
        self._ticks += 1
        return self._base + timedelta(minutes=self.minute, microseconds=self._ticks)

    def daily(self) -> str:
        """A daily cron at the current minute."""
        now = self._base + timedelta(minutes=self.minute)
        return f"{now.minute} {now.hour} * * *"


@pytest.fixture
def own_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def bucket() -> Iterator[tuple[str, str]]:
    endpoint = services.require(services.S3_ENDPOINT)
    name = new_bucket_name()
    backdoor = S3Backdoor(endpoint, name)
    backdoor.create_bucket()
    yield endpoint, name
    with contextlib.suppress(Exception):
        backdoor.drop_bucket()


def _tree(root: Path) -> dict[str, str]:
    """Each file's relative path by its id; files 0644, directories 0755."""
    rels = ("a.txt", "d1/b.txt", "gone.txt", "open.txt", "closed/c.txt", "flaky.txt", "keep.txt")
    with umask_zero():
        for rel in rels:
            path = write(root, rel, f"synthetic {rel}".encode())
            path.chmod(0o644)
            path.parent.chmod(0o755)
    return {file_id(root / rel): rel for rel in rels}


def _subject(*principals: str) -> tuple[Subject, Callable[[UUID], EffectiveScope]]:
    subject = Subject("user", "alice", [parse_principal(p) for p in principals])
    return subject, lambda sid: EffectiveScope(frozenset({sid}), subject.principals, narrowed=False)


OTHER = _subject(f"fs:other/{HOST}")
OWNER = _subject(f"fs:uid/{HOST}/{os.getuid()}", f"fs:gid/{HOST}/{os.getgid()}")


@dataclass
class World:
    url: str
    settings: Settings
    source: sources.Source
    clock: Clock
    cost: Cost
    fail: set[str]

    async def state(self) -> dict[str, AssetState]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            return await snapshot.source_state(conn, self.source.id)

    async def deleted(self, ext: str) -> bool:
        """Whether the catalog holds the item as deleted, by its last change (``state`` holds live
        items only)."""
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(
                "SELECT a.deleted_at IS NOT NULL AND c.kind = 'deleted' FROM assets a "
                "JOIN asset_changes c ON c.asset_id = a.id "
                "WHERE a.source_id = %s AND a.external_id = %s ORDER BY c.seq DESC LIMIT 1",
                (self.source.id, ext),
            )
            row = await cursor.fetchone()
        return row is not None and row[0] is True

    async def runs(self, kind: str, status: str) -> int:
        """Runs of a ``sync`` (``backfill`` or ``incremental``) or ``reconcile`` job so ended."""
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(
                "SELECT count(*) FROM sync_runs WHERE source_id = %s "
                "AND (kind = 'reconcile') = %s AND status = %s",
                (self.source.id, kind == "reconcile", status),
            )
            row = await cursor.fetchone()
        assert row is not None
        return int(row[0])

    async def visible(self, who: tuple[Subject, Callable[[UUID], EffectiveScope]]) -> set[str]:
        subject, scope = who
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            shown = await views.visible_assets(
                conn, subject, scope(self.source.id), self.source.id, limit=1000,
                freshness=FRESHNESS,
            )  # fmt: skip
        return {asset.path for asset in shown}

    async def stored_bytes(self, ext: str) -> bytes:
        """The current revision's bytes, read back from the real object store."""
        found = (await self.state())[ext]
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(
                "SELECT content_hash FROM asset_revisions WHERE id = %s",
                (found.current_revision_id,),
            )
            row = await cursor.fetchone()
        assert row is not None
        assert row[0] is not None
        store = S3ContentStore(self.settings, provider(self.url))
        return await store.get(str(row[0]))

    async def step(self, kind: str, status: str = "succeeded") -> None:
        """Make one ``kind`` job due (see the module text) and wait for its run to end so."""
        before = await self.runs(kind, status)
        if kind == "sync":
            self.clock.minute += 1
        else:
            async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
                await sources.upsert(
                    conn,
                    name=self.source.name,
                    connector_type=self.source.connector_type,
                    config=self.source.config,
                    schedule=self.source.schedule,
                    reconcile_schedule=self.clock.daily(),
                )

        async def ended() -> bool:
            return await self.runs(kind, status) > before

        await until(ended, BOUND)


def _factory(fail: set[str]) -> Callable[[], FileShareConnector]:
    class Flaky(FileShareConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            if item_ref.external_id in fail:
                fail.discard(item_ref.external_id)
                raise _SyntheticFailure("synthetic fetch failure")
            return await super().fetch(source, item_ref)

    def factory() -> FileShareConnector:
        return Flaky()

    return factory


def _patch(monkeypatch: pytest.MonkeyPatch, clock: Clock, cost: Cost) -> None:
    registry = connector_api.Registry()
    monkeypatch.setattr(connector_api, "register", registry.register)
    monkeypatch.setattr(connector_api, "get", registry.get)
    monkeypatch.setattr(connector_api, "registered_types", registry.types)
    monkeypatch.setattr(job_types, "utc_now", clock)
    page = sweep.sweep_page

    async def counted(backend: Any, known: Any, *args: Any) -> Any:
        cost.pages.append(0)
        started = time.perf_counter()
        try:
            return await page(backend, _Counted(known, cost), *args)
        finally:
            cost.seconds.append(time.perf_counter() - started)

    monkeypatch.setattr(sweep, "sweep_page", counted)


async def _no_handlers(env: Env, resources: contextlib.AsyncExitStack) -> tuple[JobHandler, ...]:
    del env, resources
    return ()


@contextlib.asynccontextmanager
async def _running(world: World) -> Any:
    stop = asyncio.Event()
    task = asyncio.create_task(
        composition.run(
            world.settings,
            stop,
            connectors=((connector.CONNECTOR_TYPE, _factory(world.fail)),),
            job_handlers=_no_handlers,
        )
    )
    try:
        yield task
    finally:
        stop.set()
        await asyncio.wait_for(task, BOUND)


async def _world(
    url: str, bucket: tuple[str, str], tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> World:
    clock, cost = Clock(), Cost()
    _patch(monkeypatch, clock, cost)
    endpoint, name = bucket
    settings = settings_for(
        url,
        tmp_path / "secrets",
        scheduler_tick_seconds=1,
        content_store_endpoint=endpoint,
        content_store_bucket=name,
        local_roots=[str(root)],
    )
    store_secrets(
        tmp_path / "secrets",
        services.require(services.S3_ACCESS_KEY),
        services.require(services.S3_SECRET_KEY),
    )
    config = {"backend": "local", "root": str(root), "base_url": BASE_URL, "principal_host": HOST}
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        created = await sources.upsert(
            conn,
            name=f"files-scheduled-{uuid4().hex[:8]}",
            connector_type=connector.CONNECTOR_TYPE,
            config=config,
            schedule="* * * * *",
            reconcile_schedule=clock.daily(),
        )
    return World(url, settings, created, clock, cost, set())


def _changes(state: dict[str, AssetState]) -> dict[str, int]:
    return {ext: found.changes for ext, found in state.items()}


def _without_evidence(state: dict[str, AssetState]) -> dict[str, AssetState]:
    return {ext: replace(found, evidence=None) for ext, found in state.items()}


async def _pass_one(world: World, root: Path, ids: dict[str, str]) -> None:
    async def both() -> bool:
        return (
            await world.runs("sync", "succeeded") >= 1
            and await world.runs("reconcile", "succeeded") >= 1
        )

    await until(both, BOUND)
    state = await world.state()
    assert {ext: found.path for ext, found in state.items()} == ids
    for ext, rel in ids.items():
        assert state[ext].live
        assert state[ext].revision_status == "fetched"
        assert await world.stored_bytes(ext) == (root / rel).read_bytes()
    assert await world.visible(OTHER) == set(ids.values())  # every file is other-readable


async def _moves(world: World, root: Path, ids: dict[str, str]) -> None:
    by_rel = {rel: ext for ext, rel in ids.items()}
    before = await world.state()
    (root / "a.txt").rename(root / "a2.txt")
    (root / "x").mkdir(0o755)
    (root / "d1").rename(root / "x" / "d1")
    (root / "gone.txt").unlink()
    (root / "open.txt").chmod(0o640)
    (root / "closed").chmod(0o754)
    await world.step("sync")
    state = await world.state()
    assert state[by_rel["a.txt"]].path == "a2.txt"
    assert state[by_rel["a.txt"]].last_change == "renamed"
    assert state[by_rel["d1/b.txt"]].path == "x/d1/b.txt"
    assert state[by_rel["d1/b.txt"]].last_change == "renamed"
    assert by_rel["gone.txt"] not in state
    assert await world.deleted(by_rel["gone.txt"])
    for rel in ("open.txt", "closed/c.txt"):
        assert state[by_rel[rel]].last_change == "changed"
        assert state[by_rel[rel]].changes == before[by_rel[rel]].changes + 1
    for rel in ("flaky.txt", "keep.txt"):
        assert state[by_rel[rel]].changes == before[by_rel[rel]].changes  # not reported
    seen_by_other = await world.visible(OTHER)
    assert seen_by_other == {"a2.txt", "x/d1/b.txt", "flaky.txt", "keep.txt"}
    seen_by_owner = await world.visible(OWNER)
    assert {"open.txt", "closed/c.txt"} <= seen_by_owner  # narrowed, not lost
    assert not {"a.txt", "d1/b.txt", "gone.txt"} & (seen_by_other | seen_by_owner)
    await world.step("reconcile")
    # reconcile deletes and changes nothing further; each read is a new evidence row (M05-21)
    assert _without_evidence(await world.state()) == _without_evidence(state)


async def _failed_fetch(world: World, root: Path, ext: str) -> None:
    before = await world.state()
    world.fail.add(ext)
    with umask_zero():
        (root / "flaky.txt").write_bytes(b"synthetic flaky, second version")
    await world.step("sync")
    state = await world.state()
    assert not world.fail, "the failing fetch ran"
    assert state[ext].revision_status == "failed"
    assert state[ext].changes == before[ext].changes + 1
    await world.step("sync")
    assert _changes(await world.state()) == _changes(state)  # nothing reported for it
    await world.step("reconcile")
    after = (await world.state())[ext]
    assert after.revision_status == "fetched"
    assert after.live
    assert await world.stored_bytes(ext) == b"synthetic flaky, second version"
    assert "flaky.txt" in await world.visible(OTHER)  # evidence read again


async def _emptied(world: World, root: Path, aside: Path) -> None:
    before = await world.state()
    for child in list(root.iterdir()):
        shutil.move(child, aside / child.name)
    try:
        await world.step("sync", "failed")
        await world.step("reconcile", "failed")
        assert await world.state() == before  # no asset changed
    finally:
        for child in list(aside.iterdir()):
            shutil.move(child, root / child.name)


async def test_scheduled_sync_and_reconcile(
    own_url: str,
    bucket: tuple[str, str],
    tmp_path: Path,
    open_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = _tree(open_root)
    aside = open_root.parent / "aside"
    aside.mkdir()
    world = await _world(own_url, bucket, tmp_path, open_root, monkeypatch)
    async with _running(world) as task:
        phases: tuple[Callable[[], Awaitable[None]], ...] = (
            lambda: _pass_one(world, open_root, ids),
            lambda: _moves(world, open_root, ids),
            lambda: _failed_fetch(world, open_root, file_id(open_root / "flaky.txt")),
            lambda: _emptied(world, open_root, aside),
        )
        for phase in phases:
            assert not task.done(), "the worker stopped early"
            await phase()
    pages, seconds = sum(world.cost.pages), sum(world.cost.seconds)
    print(f"\nsweep cost: {len(world.cost.pages)} sweep pages, {pages} live_after pages, "
          f"{seconds:.4f} s in total")  # fmt: skip
    assert world.cost.pages, "the sweep ran"
