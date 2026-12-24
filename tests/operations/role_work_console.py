"""The work of the role ``console`` (M12-36 criteria 3 and 4): every request that the page makes, in
the app that the console's process serves. The process itself is in
``tests/worker/test_database_roles.py``. Synthetic data only."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import psycopg

from brain.core.connector_api import Source
from brain.operations.database_grants_policy import Role
from tests.operations.console_write_support import ENTERED, make_bench
from tests.operations.role_work import Place, Work, scraped, seed_metrics
from tests.operations.support import CountingConnections, Harness
from tests.search.support import World


async def _ask_what_is_known(source: Source) -> None:
    """As the platform's own connectors do in a dry run."""
    (item,) = await source.known.live_after(None, 10)
    assert item.source_revision is not None
    assert item.change_key is not None
    assert item.evidence_digest is not None
    assert set(await source.known.lookup(["known"])) == {"known"}


@asynccontextmanager
async def console_work(place: Place) -> AsyncIterator[Work]:
    """Sign in, read, add, store and approve a credential, test, switch on, sync, edit, switch off
    and remove; a refused request; and the metrics, which this process serves too."""
    async with await psycopg.AsyncConnection.connect(place.url, autocommit=True) as conn:
        base = place.tmp / f"console-{uuid4().hex[:8]}"
        base.mkdir()
        owner = await make_bench(place.url, conn, base)
        await seed_metrics(conn, "console")
        role = CountingConnections(place.as_role(Role.CONSOLE))
        bench = owner.rebuilt(
            connections=role, operator_metrics_cache_seconds=0, purge_retention_seconds=86_400
        )
        bench.backend.add("item", "docs/item.txt", b"text", principals=[f"{bench.type}:group/g"])
        bench.connector.hook = _ask_what_is_known
        world = World(place.url)

        async def work() -> None:
            source = await bench.add(f"wiki-{uuid4().hex}", ENTERED)
            await bench.ok("GET", "")
            source = await bench.approve(await bench.store(source))
            await world.add(UUID(source["id"]), "known")
            tested = (await bench.post(source, "test"))["report"]
            assert tested["passed"] is True, tested
            await bench.post(source, "enable")
            await bench.post(source, "sync")
            detail = await bench.detail(source)
            source = await bench.edited(detail, {**ENTERED, "page": "2"})
            await bench.post(source, "disable")
            await bench.ok("DELETE", f"/{source['id']}")
            refused = await bench.send("GET", "", token=bench.console.token(name="nobody"))
            assert refused.status_code == 403
            console = bench.console
            await scraped(Harness(console.app, console.fake, role, console.clock))

        yield work
