"""Helpers of the scheduled sync tests (M04-5): a web source over a local static server, run by
the real worker against real PostgreSQL and the real object store. Synthetic data only.

``Rig`` holds the server, the source, the settings and the database; ``worker`` runs
``composition.run`` (or ``engine.run_worker``) in a task. Schedules are cron lines of one minute of
the hour, so a job is "due" at once and its key (``sync:<source>:<time>``) is new each time: no test
waits for a minute boundary. ``CronLines`` counts the minutes back from one instant fixed when it is
built, so a clock that crosses a minute boundary between two lines cannot give both the same due
time. Every wait is bounded and polls, none sleeps a fixed time.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from brain.config import Settings
from brain.core import connector_api, coverage, jobs, scheduler
from brain.core.catalog import sources
from brain.core.cron_calc import previous_at_or_before
from brain.core.principals import Subject
from brain.permissions import views
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.content_store_support import S3Backdoor, new_bucket_name, provider
from tests.worker.support import settings_for, store_secrets, until

from .crawl_support import Page, html
from .static_server import StaticServer

NO_SCHEDULE = None  # a cron line far off still fires once (its previous time is due): use none
FAR_OFF = "0 3 1 1 *"  # the reconcile schedule criterion 5 names
BOUND = 90.0  # seconds for one scheduled job
FRESHNESS = Freshness(24 * 3600)
PAGES = ("a", "b", "c", "d", "gone", "locked", "moved", "flaky")


def body_of(name: str, version: int = 1) -> Page:
    return html(title=f"Page {name}", body=f"<p>synthetic page {name} version {version}</p>")


def home(*names: str) -> Page:
    return html(*(f"/{name}" for name in names), title="Home", body="<p>synthetic home</p>")


def first_pass_pages() -> dict[str, Page]:
    pages = {"/": home(*PAGES)}
    pages.update({f"/{name}": body_of(name) for name in PAGES})
    return pages


@contextlib.contextmanager
def registered_web() -> Iterator[None]:
    """The type ``web`` registered once per test process (the module-level registry cannot forget
    a type), through the worker's own entry."""
    from brain.worker.connectors import CONNECTORS

    for connector_type, factory in CONNECTORS:
        if connector_type == "web" and connector_type not in connector_api.registered_types():
            connector_api.register(connector_type, factory)
    yield


@contextlib.contextmanager
def bucket() -> Iterator[tuple[str, str]]:
    endpoint = services.require(services.S3_ENDPOINT)
    name = new_bucket_name()
    backdoor = S3Backdoor(endpoint, name)
    backdoor.create_bucket()
    try:
        yield endpoint, name
    finally:
        with contextlib.suppress(Exception):
            backdoor.drop_bucket()


@contextlib.contextmanager
def database() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def rows(url: str, query: str, *params: Any) -> list[tuple[Any, ...]]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(query.encode(), params)
        return [tuple(row) for row in await cursor.fetchall()]


def web_config(server: StaticServer, **extra: Any) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "seeds": [{"url": f"{server.base}/"}],
        "include": [{"scheme": "http", "host": "127.0.0.1", "port": server.port}],
        "min_delay_seconds": 0,
        "batch_pages": 3,
    }
    return settings | extra


def utc_now() -> datetime:
    return datetime.now(UTC)


def minute_cron(anchor: datetime, back: int) -> str:
    """A cron line for the minute ``back`` minutes before ``anchor``: due at once."""
    return f"{(anchor - timedelta(minutes=back)).minute} * * * *"


@dataclass
class CronLines:
    """Cron lines that are each due now, with a due time (so a job key) of their own."""

    clock: Callable[[], datetime] = utc_now
    back: int = 0
    anchor: datetime = field(init=False)
    handed: set[datetime] = field(default_factory=set, init=False)

    def __post_init__(self) -> None:
        self.anchor = self.clock()

    def next_cron(self) -> str:
        self.back += 1
        line = minute_cron(self.anchor, self.back)
        due = previous_at_or_before(line, self.clock())
        # A repeated job key enqueues nothing: fail here, not after ``BOUND``.
        assert due not in self.handed, f"cron line {line!r} repeats the due time {due.isoformat()}"
        self.handed.add(due)
        return line


@dataclass
class Rig:
    url: str
    secrets_dir: Path
    endpoint: str
    bucket: str
    server: StaticServer
    source: sources.Source
    settings: Settings
    cron_lines: CronLines = field(default_factory=CronLines)

    def next_cron(self) -> str:
        return self.cron_lines.next_cron()

    async def schedule(self, *, sync: str | None = None, reconcile: str | None = None) -> None:
        """Set the schedules; ``None`` means no schedule, so nothing of that kind becomes due."""
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            await sources.upsert(
                conn,
                name=self.source.name,
                connector_type="web",
                config=dict(self.source.config),
                schedule=sync,
                reconcile_schedule=reconcile,
            )

    async def hold_reconcile(self, cron: str) -> None:
        """Queue, never to run, the reconcile job that ``cron`` makes due now."""
        now = datetime.now(UTC)
        due = previous_at_or_before(cron, now)
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            await jobs.enqueue(
                conn,
                scheduler.RECONCILE,
                {"source_id": str(self.source.id)},
                scheduler.job_key(scheduler.RECONCILE, self.source.id, due),
                now + timedelta(days=30),
                clock=lambda: now,
            )

    async def coverage_total(self) -> tuple[int, int, int]:
        """(live assets, discovered or indexed, anything else) over the source's collections."""
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            found = await coverage.counts(conn, self.source.id)
        return (
            sum(c.total for c in found),
            sum(c.discovered + c.indexed for c in found),
            sum(c.stale + c.denied + c.skipped + c.failed for c in found),
        )

    async def runs(self, *kinds: str) -> list[tuple[Any, ...]]:
        """Finished runs of the given kinds: (kind, status, started_at, finished_at, counts)."""
        return await rows(
            self.url,
            "SELECT kind, status, started_at, finished_at, counts FROM sync_runs "
            "WHERE source_id = %s AND kind = ANY(%s) AND status <> 'running' ORDER BY started_at",
            self.source.id,
            list(kinds),
        )

    async def sync_once(self, *, expect: str = "succeeded") -> tuple[Any, ...]:
        """Make one more ``sync`` due and return its finished run."""
        before = len(await self.runs("backfill", "incremental"))
        await self.schedule(sync=self.next_cron())
        return await self._wait_run(("backfill", "incremental"), before, expect)

    async def reconcile_once(self, *, expect: str = "succeeded") -> tuple[Any, ...]:
        before = len(await self.runs("reconcile"))
        await self.schedule(reconcile=self.next_cron())
        return await self._wait_run(("reconcile",), before, expect)

    async def _wait_run(self, kinds: tuple[str, ...], before: int, expect: str) -> tuple[Any, ...]:
        async def done() -> bool:
            return len(await self.runs(*kinds)) > before

        await until(done, BOUND)
        run = (await self.runs(*kinds))[before]
        assert run[1] == expect, run[4]
        return run

    async def assets(self) -> dict[str, dict[str, Any]]:
        """Every asset of the source by its path-free id: deletion, revision, evidence."""
        found = await rows(
            self.url,
            "SELECT a.external_id, a.deleted_at IS NOT NULL, a.canonical_url, r.source_revision, "
            "r.content_hash, e.status, e.principals FROM assets a "
            "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
            "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id "
            "WHERE a.source_id = %s",
            self.source.id,
        )
        return {
            str(row[0]): {
                "deleted": row[1],
                "url": row[2],
                "revision": row[3],
                "hash": row[4],
                "evidence": None if row[5] is None else (row[5], tuple(row[6])),
            }
            for row in found
        }

    async def changes(self, external_id: str) -> list[tuple[str, str | None]]:
        found = await rows(
            self.url,
            "SELECT c.kind, c.source_revision FROM asset_changes c "
            "JOIN assets a ON a.id = c.asset_id "
            "WHERE a.source_id = %s AND a.external_id = %s ORDER BY c.seq",
            self.source.id,
            external_id,
        )
        return [(str(kind), revision) for kind, revision in found]

    async def visible(self) -> list[views.VisibleAsset]:
        """What a reader with no principal sees, through the read path's own query."""
        subject = Subject("user", "m045-reader", [])
        scope = EffectiveScope(frozenset({self.source.id}), subject.principals, narrowed=False)
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            return await views.visible_assets(
                conn, subject, scope, self.source.id, limit=1000, freshness=FRESHNESS
            )

    async def content(self, content_hash: str) -> bytes:
        from brain.core.s3_content_store import S3ContentStore

        return await S3ContentStore(self.settings, provider(self.url)).get(content_hash)

    def url_of(self, path: str) -> str:
        return f"{self.server.base}{path}"


@contextlib.asynccontextmanager
async def rig(
    tmp_path: Path,
    *,
    pages: dict[str, Page] | None = None,
    delay: float = 0.0,
    config: dict[str, Any] | None = None,
    sync_batch_size: int | None = None,
    allow: bool = True,
    **settings: Any,
) -> AsyncIterator[Rig]:
    """A database, a bucket, a static server and one web source, ready for a worker."""
    with database() as url, bucket() as (endpoint, bucket_name):
        server = StaticServer(first_pass_pages() if pages is None else pages, delay=delay)
        with server:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                created = await sources.upsert(
                    conn,
                    name=f"static-{server.port}",
                    connector_type="web",
                    config=web_config(server) | (config or {}),
                    schedule=NO_SCHEDULE,
                    reconcile_schedule=NO_SCHEDULE,
                )
            fields: dict[str, Any] = {
                "scheduler_tick_seconds": 1,
                "worker_concurrency": 1,
                "content_store_endpoint": endpoint,
                "content_store_bucket": bucket_name,
                "fetch_allow": [
                    {
                        "sources": [str(created.id)],
                        "host": "127.0.0.1",
                        "ports": [server.port],
                        "networks": ["127.0.0.1/32"],
                    }
                ]
                if allow
                else [],
            }
            if sync_batch_size is not None:
                fields["sync_batch_size"] = sync_batch_size
            secrets_dir = tmp_path / "secrets"
            built = settings_for(url, secrets_dir, **(fields | settings))
            store_secrets(
                secrets_dir,
                services.require(services.S3_ACCESS_KEY),
                services.require(services.S3_SECRET_KEY),
            )
            yield Rig(url, secrets_dir, endpoint, bucket_name, server, created, built)


@contextlib.asynccontextmanager
async def worker(settings: Settings) -> AsyncIterator[asyncio.Task[None]]:
    """``composition.run`` with ``connectors=()`` (the type is registered by ``registered_web``)."""
    from brain.worker import composition

    stop = asyncio.Event()
    task = asyncio.create_task(composition.run(settings, stop, connectors=()))
    try:
        yield task
    finally:
        stop.set()
        await asyncio.wait_for(task, BOUND)


def only(found: list[tuple[Any, ...]]) -> tuple[Any, ...]:
    assert len(found) == 1, found
    return found[0]
