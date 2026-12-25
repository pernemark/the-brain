"""The operator listener and the console on a frozen path to the database (M12-56 criterion 5 of
``docs/work/M12-56.md``). Real PostgreSQL behind ``brain.testing.freezing_proxy``, the pool that the
app would open itself; synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.core.db import Database
from brain.operations import console_dry_run, dry_run
from brain.testing.freezing_proxy import FreezingProxy, freezing_proxy
from tests.api.frozen_support import timed
from tests.api.read_support import CountingFactory, pool_settings
from tests.operations.console_support import LIST, Console, add, build_console, directories
from tests.operations.console_write_support import Bench, make_bench, seen
from tests.operations.fact_support import ROUTES, Catalog
from tests.operations.support import OPERATOR, AConn, operator

pytestmark = pytest.mark.anyio

BUDGET = 1
LIMIT = BUDGET + 2 + 1.5
PSYCOPG = 10.0
"""What psycopg takes to give up a statement that is cancelled once on a frozen path."""


@dataclass
class Behind:
    proxy: FreezingProxy
    factory: CountingFactory
    console: Console

    async def ask(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.console.token()}"}
        transport = httpx.ASGITransport(app=self.console.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            body = b"{}" if method == "POST" else None
            return await client.request(method, path, headers=headers, content=body, **kwargs)


@asynccontextmanager
async def behind(url: str, base: Path) -> AsyncIterator[Behind]:
    base.mkdir()
    async with freezing_proxy(url) as (proxy, proxied):
        database = Database(pool_settings(proxied, base, database_pool_max=2))
        await database.open()
        try:
            factory = CountingFactory(database.connection)
            console = build_console(
                url,
                connections=factory,
                operator_timeout_seconds=BUDGET,
                operator_metrics_cache_seconds=0,
                **directories(base),
            )
            yield Behind(proxy, factory, console)
        finally:
            proxy.thaw()
            await database.close()


async def _one(
    alone: asyncio.Lock, url: str, base: Path, method: str, path: str, freeze_at: bytes
) -> tuple[int, bool, int, int]:
    """The status during the freeze, whether it came in time, the connections still out, and the
    status of the same request once the path is back. The two requests that have to succeed run
    ``alone``: all cases at once can need more than their second on a busy machine."""
    async with behind(url, base) as app:
        async with alone:
            assert (await app.ask(method, path)).status_code == 200
        app.proxy.freeze_at(freeze_at)
        status, seconds = await timed(app.proxy, app.ask(method, path), LIMIT)
        held = app.factory.open
        app.proxy.thaw()
        async with alone:
            return status, seconds < LIMIT, held, (await app.ask(method, path)).status_code


async def test_a_scrape_a_read_and_a_write_end_within_their_budget(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    await operator(aconn)
    source: UUID = await add(aconn, "one")
    await Catalog(aconn).collection(source, "A")
    of_one = f"source={source}"
    cases = {
        "scrape, the ending waits": ("GET", "/metrics", b"ROLLBACK"),
        "read, a statement runs": ("GET", LIST, b"service_identities"),
        "write, the commit waits": ("POST", f"{LIST}/{source}/disable", b"COMMIT"),
        "gaps": ("GET", ROUTES["list_gaps"], b"coverage_counts"),
        "collections": ("GET", f"{ROUTES['list_collections']}?{of_one}", b"external_id"),
        "a collection": ("GET", f"{ROUTES['get_collection']}?{of_one}&collection=A", b"retired_at"),
        "an identity": ("GET", f"{ROUTES['get_operator']}?name={OPERATOR}", b"principals"),
        "the roles": ("GET", ROUTES["check_database_roles"], b"pg_roles"),
        "stalls": ("GET", ROUTES["list_stalls"], b"extraction_stalls"),
    }
    alone = asyncio.Lock()
    found = await asyncio.gather(
        *(_one(alone, db_url, tmp_path / str(n), *case) for n, case in enumerate(cases.values()))
    )
    assert dict(zip(cases, found, strict=True)) == dict.fromkeys(cases, (503, True, 0, 200))


async def test_a_connection_test_cancelled_during_the_freeze_ends(
    db_url: str, aconn: AConn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its task is cancelled once, so psycopg's own bound ends it; then another one may run."""
    bench: Bench = await make_bench(db_url, aconn, tmp_path)
    source = await bench.add("wiki", {})
    async with freezing_proxy(db_url) as (proxy, proxied):
        database = Database(pool_settings(proxied, tmp_path, database_pool_max=2))
        await database.open()
        try:
            factory = CountingFactory(database.connection)
            used = bench.rebuilt(connections=factory)
            real = dry_run.dry_run

            async def freezing(*args: Any, **kwargs: Any) -> Any:
                proxy.freeze()  # before the test's first statement
                return await real(*args, **kwargs)

            monkeypatch.setattr(console_dry_run, "dry_run", freezing)
            monkeypatch.setattr(console_dry_run, "wait_seconds", 1.0)
            path = f"/{source['id']}/test"
            status, seconds = await timed(proxy, used.send("POST", path, seen(source)), LIMIT)
            assert (status, seconds < LIMIT, factory.open) == (503, True, 1)
            async with asyncio.timeout(PSYCOPG + 3):
                while factory.open:
                    await asyncio.sleep(0.05)
            proxy.thaw()
            monkeypatch.setattr(console_dry_run, "dry_run", real)
            monkeypatch.setattr(console_dry_run, "wait_seconds", 30.0)
            assert (await used.send("POST", path, seen(source))).status_code == 200
        finally:
            proxy.thaw()
            await database.close()
