"""The work of each kind of process as its database role (M12-36 criteria 3 and 4).

A **work** sets its data up as the owner of the tables and gives a function that does the process's
work as a login user of the role, and asserts that it ends as it does with the owner's rights. The
same works show that a role is enough (``test_role_runs.py``) and that no grant of it is superfluous
(``role_minimum.py``). Synthetic data only.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI

from brain.api.app import create_app
from brain.config import Settings
from brain.core import service_identities
from brain.core.pipeline_trigger import trigger_key
from brain.core.s3_content_store import S3ContentStore
from brain.operations.app import create_operator_app
from brain.operations.database_grants_policy import Role
from brain.testing import services
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.item_support import FAKE, ItemWorld, Recorder, fake
from tests.api.read_support import WIDE_LIMITS, CountingFactory, Reads
from tests.api.run_support import FORBIDDEN_BODY, CountingAuthenticator, connections_to
from tests.api.search_support import CAPTURED, SearchWorld, assets_of, people, search_world
from tests.api.test_related_route import World as RelatedWorld
from tests.extraction.job_support import World as Extraction
from tests.operations import support as operator_support
from tests.operations.database_role_support import RoleSet
from tests.operations.purge_support import bucket_of_its_own
from tests.search.support import ALICE
from tests.worker.support import database_fields, store_secrets

Work = Callable[[], Awaitable[None]]
OLDER = "the revision before"


@dataclass(frozen=True)
class Place:
    """A database after ``apply``, its owner's URL, and a directory."""

    roles: RoleSet
    url: str
    tmp: Path

    def as_role(self, role: Role) -> str:
        return self.roles.url(self.url, role)

    def settings(self, role: Role, **more: Any) -> Settings:
        """A process's settings with the database user of ``role``."""
        secrets = self.tmp / f"secrets-{uuid4().hex[:8]}"
        secrets.mkdir(parents=True)
        store_secrets(
            secrets,
            services.require(services.S3_ACCESS_KEY),
            services.require(services.S3_SECRET_KEY),
        )
        return Settings.model_validate({**database_fields(self.as_role(role), secrets), **more})


def object_store(bucket: str) -> dict[str, Any]:
    return {
        "content_store_endpoint": services.require(services.S3_ENDPOINT),
        "content_store_bucket": bucket,
        "content_store_region": "us-east-1",
    }


MakeWork = Callable[[Place], AbstractAsyncContextManager[Work]]


@contextmanager
def denials() -> Iterator[list[str]]:
    """The text of every refusal by the server in this process meanwhile, also one that the code
    under test turned into an outcome or a log line. A table that "does not exist" is one: that is
    the answer without ``USAGE`` on its schema."""
    found: list[str] = []
    kinds = (psycopg.errors.InsufficientPrivilege, psycopg.errors.UndefinedTable)
    made = psycopg.Error.__init__

    def recorded(self: Any, *args: Any, **kwargs: Any) -> None:
        found.append(str(args[0]) if args else "")
        made(self, *args, **kwargs)

    for kind in kinds:
        kind.__init__ = recorded  # type: ignore[method-assign]
    try:
        yield found
    finally:
        for kind in kinds:
            del kind.__init__


# --- the API --------------------------------------------------------------------------------------


@dataclass
class ApiWorld:
    """The read API's app as ``brain_api``, not yet started, and synthetic data behind it."""

    app: FastAPI
    world: SearchWorld
    reads: Reads
    items: ItemWorld
    texts: dict[UUID, tuple[str, str | None]]
    found: set[str]
    """What a search for ``needle`` finds for ``alice``: a page and a file of code."""
    root: str
    """A document with two edges in two steps, one stale."""
    robot: str


@asynccontextmanager
async def api_world(place: Place) -> AsyncIterator[ApiWorld]:
    """The app with its own pool and content store, over documents, code, relations and items."""
    fake = FakeAuthenticator()
    async with contextlib.AsyncExitStack() as stack:
        _, bucket = stack.enter_context(bucket_of_its_own())
        world = await stack.enter_async_context(search_world(place.url))
        conn = await stack.enter_async_context(
            await psycopg.AsyncConnection.connect(place.url, autocommit=True)
        )
        settings = place.settings(Role.API, **WIDE_LIMITS, **object_store(bucket))
        app = create_app(
            settings,
            authenticator=CountingAuthenticator(fake),
            mapping_provider=people(),
            engines=world.engines,
        )
        reads = world.reads = Reads(app, fake, CountingAuthenticator(fake))
        source = await world.source(complete=False)
        page = await world.page(source, "page", title="A page")
        code = await world.repository(source, {"main.py": b"needle\n"})
        related = RelatedWorld(conn, reads, source)
        for name in ("root", "one", "two"):
            await related.doc(name, groups=(ALICE,))
        await related.record("root", related.claim("root", "one", qualifier="by hand"))
        await related.record("one", related.claim("one", "two", method="embedding"))
        await related.stale("root")
        items, texts = await readable(place, settings, reads)
        robot = f"robot-{uuid4().hex[:8]}"
        await service_identities.upsert(conn, robot)
        await service_identities.set_principals(conn, robot, [ALICE])
        await service_identities.set_sources(conn, robot, [source, items.source])
        wanted = {str(page.asset), *(str(item.asset) for item in code.values())}
        root = related.docs["root"].id
        yield ApiWorld(app, world, reads, items, texts, wanted, root, robot)


@asynccontextmanager
async def api_work(place: Place) -> AsyncIterator[Work]:
    """``/readyz``, ``/search`` over documents and code, ``/related`` and ``/read`` for a user and
    for a service identity, and the refusals."""
    async with api_world(place) as made:
        world, reads, items = made.world, made.reads, made.items
        texts, robot = made.texts, made.robot

        async def work() -> None:
            ready = await reads.get("/readyz")
            assert (ready.status_code, ready.json()["status"]) == (200, "ok"), ready.text
            for token in (reads.token("user", "alice"), reads.token("service", robot)):
                found = await world.answer(token=token)
                assert set(assets_of(found)) == made.found
                assert CAPTURED.strftime("%Y-%m-%dT%H:%M:%S") in str(found)
                around = await reads.get(f"/related/{made.root}", token, params={"depth": "2"})
                assert around.status_code == 200, around.text
                assert len(around.json()["edges"]) == 2
                for asset, (status, content) in texts.items():
                    read = (await reads.get(f"/read/{asset}", token)).json()
                    assert (read["status"], read["results"][0]["content"]) == (status, content)
                older = [
                    (await reads.get(f"/read/{asset}", token, params={"revision": OLDER})).json()
                    for asset in texts
                ]
                given = [r["content"] for read in older for r in read["results"]]
                assert given == ["as it was\n"]
            nobody = await reads.get("/search", params={"query": "needle"})
            assert nobody.status_code == 401
            unknown = await world.search(token=reads.token("service", f"no-{robot}"))
            assert (unknown.status_code, unknown.content) == (403, FORBIDDEN_BODY)
            hidden = await world.search(who="eve")
            assert (hidden.status_code, assets_of(hidden.json())) == (200, [])
            for asset in texts:
                assert (await items.get(asset, who="eve")).status_code == 404

        async with made.app.router.lifespan_context(made.app):
            yield work


async def readable(
    place: Place, settings: Settings, reads: Reads
) -> tuple[ItemWorld, dict[UUID, tuple[str, str | None]]]:
    """Items for ``/read`` in the content store of ``settings``, with the status and the text that
    each gives: one read from its source, one from its extraction, one from the parts of a large one
    (M10-15), one whose extraction failed and one that no extractor takes."""
    extraction = Extraction(place.url)
    store = S3ContentStore(settings, extraction.connect)
    extraction.store = store  # type: ignore[assignment]
    items = ItemWorld(extraction, Recorder(store), reads, CountingFactory(connections_to("")))
    items.source = await items.new_source()
    mine = (ALICE,)
    await items.item("text", b"as it was\n", revision=OLDER, groups=mine)
    text = await items.item("text", b"as it is\n", groups=mine)
    document = await items.item(
        "document", fake("layout paged", "at page=1", "text a paragraph"), FAKE, groups=mine
    )
    page = "word " * 60_000
    large = await items.item(
        "large",
        fake("layout paged", *(f"at page={n}\ntext {n} {page}" for n in range(1, 5))),
        FAKE,
        groups=mine,
    )
    failed = await items.item("failed", b"not the format", FAKE, groups=mine)
    unknown = await items.item("unknown", b"some", "application/x-brain-none", groups=mine)
    await items.extract()
    assert await extraction.rows("SELECT 1 FROM extraction_parts")  # what ``large`` is read from
    return items, {
        text.asset: ("ok", "as it is\n"),
        document.asset: ("ok", "a paragraph"),
        large.asset: ("ok", "1 " + "word " * 3_999),
        failed.asset: ("unreadable", None),
        unknown.asset: ("unreadable", None),
    }


# --- the metrics listener -------------------------------------------------------------------------


async def seed_metrics(conn: psycopg.AsyncConnection[Any], prefix: str) -> None:
    """An operator, and rows behind every metric family."""
    now = operator_support.NOW
    await operator_support.operator(conn)
    source = await operator_support.source(conn, "web", f"{prefix}-metrics")
    for kind, job in (("incremental", "sync"), ("reconcile", "reconcile")):
        key = f"{prefix}-{kind}"
        await operator_support.run(conn, source, kind, "succeeded", now, job_key=key)
        await operator_support.job(
            conn, job, "succeeded", now, key=key, payload={"source_id": str(source)}
        )
    await operator_support.run(conn, source, "incremental", "running", now)
    await conn.execute("UPDATE sync_runs SET fetched_bytes = 7 WHERE source_id = %s", (source,))
    ((run,),) = await (
        await conn.execute(
            "SELECT id FROM sync_runs WHERE source_id = %s AND kind = 'incremental' "
            "AND status = 'succeeded'",
            (source,),
        )
    ).fetchall()
    for kind in ("index", "code_index"):
        payload = {"source_id": str(source), "run_id": str(run)}
        await operator_support.job(
            conn, kind, "queued", now, key=trigger_key(kind, run), payload=payload
        )
    await conn.execute(  # its last_success_at too
        "INSERT INTO purge_record VALUES (true, now(), now(), now(), 0, 1, 1, 1, 0, 0, 0)"
    )
    await conn.execute(
        "INSERT INTO job_costs (source_id, kind, outcome, attempts, seconds)"
        " VALUES (%s, 'sync', 'succeeded', 1, 1.5)",
        (source,),
    )


@asynccontextmanager
async def metrics_work(place: Place) -> AsyncIterator[Work]:
    """The listener with its own pool: a scrape with every family, and a refused one."""
    async with await psycopg.AsyncConnection.connect(place.url, autocommit=True) as conn:
        await seed_metrics(conn, "listener")
    fake = FakeAuthenticator()
    app = create_operator_app(
        place.settings(
            Role.METRICS,
            operator_identities=[operator_support.OPERATOR],
            operator_metrics_cache_seconds=0,
            purge_retention_seconds=86_400,
        ),
        authenticator=fake,
        clock=operator_support.Clock(),
    )
    harness = operator_support.Harness(app, fake, None, operator_support.Clock())

    async def work() -> None:
        await scraped(harness)
        refused = await harness.get(harness.token(name="nobody"))
        assert refused.status_code == 403

    async with app.router.lifespan_context(app):
        yield work


async def scraped(harness: Any) -> None:
    """One scrape, with the metrics that ``seed_metrics`` has rows for."""
    answer = await harness.get(harness.token())
    assert answer.status_code == 200, answer.text
    for name in (
        *("brain_sources{", "brain_sync_runs{", "brain_sync_run_last_success_timestamp_seconds{"),
        *("brain_jobs{", "brain_jobs_oldest_due_age_seconds{", "brain_ingestion_waiting_age"),
        *("brain_job_attempts_total{", "brain_sync_fetched_bytes{", "brain_purge_last_success"),
    ):
        assert name in answer.text, name
