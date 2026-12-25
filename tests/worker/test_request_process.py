"""The worker's process and its engine beside the requests of an operator (M13-21 criteria 1, 6 and
7). Real PostgreSQL, OpenSearch and processes, synthetic data only.

Mutations: a rebuild on the engine's pool; the loop's error ending the worker."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import signal
import threading
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.config import Settings
from brain.core import db, jobs, operator_request_process
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.core.operator_request_loop import RequestLoop
from brain.core.operator_request_steps_policy import Steps
from brain.core.operator_requests import Request
from brain.operations.database_grants_policy import Role
from brain.search.opensearch_client import OpenSearchClient
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.fake_content_store import FakeContentStore
from brain.worker import composition, rebuild_index, request_steps
from tests.operations.database_role_support import RoleSet, execute, granted_database, role_set
from tests.search.query_support import find, ids
from tests.search.support import World
from tests.worker.request_support import CHECK, REBUILD, REINDEX, Holding, Site, report
from tests.worker.support import enqueue, state_of, until
from tests.worker.test_main import started

pytestmark = pytest.mark.anyio

BOUND = 60.0
CANARY = "LEAK-CANARY-TEXT"


@pytest.fixture
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
async def site(roles: RoleSet, tmp_path: Path) -> AsyncIterator[Site]:
    with granted_database(roles) as url:
        made = Site(url, tmp_path)
        await made.identities()
        try:
            yield made
        finally:
            await made.world.drop_indexes()


async def written_again(world: World, source: UUID) -> None:
    """Until the documents of ``source`` are those of the catalog again, after this damaged one."""
    ((item,),) = await world.rows("SELECT id FROM assets WHERE source_id = %s LIMIT 1", source)

    async def there() -> bool:
        return [each["title"] for each in await world.of(item)] == ["as it was"]

    await until(there, BOUND)


async def test_the_process_carries_out_each_action(site: Site, roles: RoleSet) -> None:
    """``python -m brain.worker`` with the login of its database role."""
    world = site.world
    source = await world.source()
    item = await world.add(source, "one", link=None, title="as it was")
    await world.run(source)
    index = await world.index()
    ((document, _),) = (await world.documents()).items()
    damage = {"doc": {"title": "damaged"}}
    answer = await world.call("POST", f"/{index}/_update/{document}?refresh=true", damage)
    assert answer.status_code == 200
    reindex = await site.ask(REINDEX, source)
    check = await site.ask(CHECK)
    own = roles.url(site.url, Role.WORKER)
    with started(own, site.directory, "brain.worker", **site.environment()) as worker:
        found = await site.ended(reindex)
        assert found.state == "done"
        assert (await site.ended(check)).state == "done"
        job = UUID(report(found)[2]["job_id"])

        async def done() -> bool:
            return await state_of(site.url, job) == "succeeded"

        await until(done, BOUND)
        assert [each["title"] for each in await world.of(item)] == ["as it was"]
        worker.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(worker.wait) == 0
    assert "InsufficientPrivilege" not in worker.output()

    rebuild, after = await site.ask(REBUILD), await site.ask(CHECK)
    with started(own, site.directory, "brain.worker", **site.environment()) as worker:
        found = await site.ended(rebuild)
        assert found.state == "done", found.result
        made = report(found)[2]
        assert (await world.index(), made["replaced"]) == (made["index"], 1)
        assert made["index"] != index
        assert report(await site.ended(after))[2]["state"] == "ok"
        worker.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(worker.wait) == 0
    assert "InsufficientPrivilege" not in worker.output()


async def found_by_a_reader(site: Site, *sources: UUID) -> set[UUID]:
    return set(ids(await find(site.world, "kingfisher", *sources)))


@pytest.mark.parametrize(
    ("where", "change", "pending"),
    [("before", None, 1), ("after", None, 0), ("after", "added", 1), ("after", "deleted", 1)],
)
async def test_a_stop_during_a_rebuild(
    site: Site, roles: RoleSet, where: str, change: str | None, pending: int
) -> None:
    """Before the switch the check misses what the build had come to, here the one item of the first
    source. After it the check misses only what changed, as the catch-up did not run."""
    world = site.world
    made: dict[UUID, set[UUID]] = {}
    for _ in range(2):
        source = await world.source()
        made[source] = {await world.add(source, "one", link=None, title="kingfisher one")}
        await world.run(source)
    await world.refresh()
    everything = set().union(*made.values())
    assert await found_by_a_reader(site, *made) == everything
    old = await world.index()
    number, waiting = await site.ask(REBUILD), await site.ask(CHECK)
    own = roles.url(site.url, Role.WORKER)
    launcher = ("tests.worker.request_launcher", where, str(site.directory))
    readable = set(everything)
    with started(own, site.directory, *launcher, **site.environment()) as worker:

        async def held() -> bool:
            return (site.directory / "held").exists()

        await until(held, BOUND)
        first = next(iter(made))
        if change == "added":
            await world.add(first, "new", link=None, title="kingfisher new")
        if change == "deleted":
            await world.delete(first, "one")
            readable -= made[first]
        assert await found_by_a_reader(site, *made) == readable
        worker.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(worker.wait) == 0
    assert "worker_stopped" in worker.output()
    found = await site.get(number)
    assert (found.state, found.failed_code) == ("failed", "stopped")
    assert report(found) == ("unknown", "stopped", None)
    assert (await site.get(waiting)).state == "queued"

    in_use = await world.index()  # one
    assert (in_use == old) == (where == "before")
    assert len(await world.documents()) == 2  # one that was deleted has its document still
    assert await found_by_a_reader(site, *made) == readable
    checked = await site.check()
    assert (checked.state, checked.pending) == ("pending" if pending else "ok", pending)

    for source in made:
        await world.run(source)
    await world.refresh()
    assert (await site.check()).state == "ok"
    documents = {"added": 3, "deleted": 1}.get(change or "", 2)
    assert len(await world.documents()) == documents
    seen = await found_by_a_reader(site, *made)
    assert len(seen) == documents
    assert seen >= readable
    async with site.loop():
        assert (await site.ended(await site.ask(REBUILD))).state == "done"
    assert await world.indexes() == [await world.index()]


async def test_a_rebuild_whose_person_cannot_be_looked_at_ends_with_the_lease(
    site: Site, roles: RoleSet
) -> None:
    await site.indexed_source()
    old = await site.world.index()
    number = await site.ask(REBUILD)
    own = roles.url(site.url, Role.WORKER)
    launcher = ("tests.worker.request_launcher", "before", str(site.directory))
    with started(own, site.directory, *launcher, **site.environment()) as worker:

        async def held() -> bool:
            return (site.directory / "held").exists()

        async def refused() -> bool:
            return "InsufficientPrivilege" in worker.output()

        await until(held, BOUND)
        with psycopg.connect(site.url, autocommit=True) as conn:
            execute(conn, "REVOKE SELECT ON service_identities FROM {}", roles.role(Role.WORKER))
        await until(refused, BOUND)
        assert (await site.get(number)).state == "running"
        (site.directory / "later").touch()
        found = await site.ended(number)
        worker.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(worker.wait) == 0
    assert found.failed_code == "unavailable"
    assert report(found) == ("unknown", "unavailable", None)
    assert await site.world.index() == old


# --- beside the engine ----------------------------------------------------------------------------

FOR_A_REQUEST: ContextVar[bool] = ContextVar("for_a_request", default=False)


class Counted(db.Database):
    """A pool that knows who took a connection from it."""

    made: list[Counted]

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.most = settings.database_pool_max
        self.taken: list[bool] = []  # whether for a request
        self.made.append(self)

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        self.taken.append(FOR_A_REQUEST.get())
        async with super().connection() as conn:
            yield conn


async def carry_requests(settings: Settings, stop: asyncio.Event) -> None:
    FOR_A_REQUEST.set(True)  # for all that this task starts
    await request_steps.run(settings, stop)


@contextlib.asynccontextmanager
async def composed(settings: Settings, **more: Any) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(
        composition.run(
            settings,
            stop,
            **{"connectors": (), "store_factory": lambda s, c: FakeContentStore(c), **more},
        )
    )
    try:
        yield
        assert not task.done(), "the worker ended"
    finally:
        stop.set()
        await asyncio.wait_for(task, BOUND)


async def synced(url: str, name: str) -> None:
    """A sync of a new source from its queueing to its end."""
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        source = await sources.upsert(conn, name=name, connector_type=name)
        payload = {"source_id": str(source.id)}
        job = await jobs.enqueue(conn, "sync", payload, f"sync-{name}")

    async def done() -> bool:
        return await state_of(url, job) == "succeeded"

    await until(done, BOUND)


def connector_of(name: str) -> tuple[str, Any]:
    backend = FakeBackend()
    backend.add("a", "docs/a.txt", b"synthetic text", principals=[f"{name}:group/g"])
    made = FakeConnector(backend, connector_type=name, principal_namespaces=frozenset({name}))
    return name, lambda: made


async def test_a_sync_runs_to_its_end_during_a_rebuild(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.indexed_source()
    held = asyncio.Event()
    made: list[Holding] = []
    # One store of objects, as in a deployment; each has the connections of its owner.
    objects: dict[str, bytes] = {}

    def store(settings: Settings, connect: Any) -> FakeContentStore:
        made_store = FakeContentStore(connect)
        made_store._objects = objects
        return made_store

    def client(settings: Settings) -> OpenSearchClient:
        made.append(Holding("before", held.set))
        return OpenSearchClient(settings, made[-1])

    Counted.made = []
    monkeypatch.setattr(db, "Database", Counted)
    monkeypatch.setattr(rebuild_index, "OpenSearchClient", client)
    monkeypatch.setattr(rebuild_index, "S3ContentStore", store)
    monkeypatch.setattr("brain.core.operator_request_loop.EXTEND_SECONDS", 0.02)
    number = await site.ask(REBUILD)
    name = f"we{uuid4().hex[:8]}"
    settings = site.settings(database_pool_max=4, worker_concurrency=1)
    most = 0
    counted = asyncio.Event()

    async def counting() -> None:
        nonlocal most
        while not counted.is_set():
            ((now,),) = await site.world.rows(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'brain' "
                "AND datname = current_database()"
            )
            most = max(most, now)
            await asyncio.sleep(0.01)

    count = asyncio.create_task(counting())
    try:
        async with composed(
            settings,
            connectors=(connector_of(name),),
            carry_requests=carry_requests,
            store_factory=store,
        ):
            await asyncio.wait_for(held.wait(), BOUND)
            await synced(site.url, name)
            assert (await site.get(number)).state == "running"
            made[0].go.set()
            assert report(await site.ended(number))[:2] == ("done", None)
    finally:
        counted.set()  # not cancelled: that can cut the closing of its connection
        await count
    engine, own = Counted.made
    assert engine.taken
    assert not any(engine.taken)
    assert own.taken
    assert all(own.taken)
    assert (engine.most, own.most) == (4, 3)  # and one that keeps the lease
    assert 0 < most <= 4 + 4


@pytest.mark.parametrize("what", ["the loop", "a rebuild"])
async def test_a_secrets_volume_that_hangs_holds_no_sync(
    site: Site, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """The files are read beside the event loop (as M12-66 has it for a source's credentials)."""
    reached, answers = threading.Event(), threading.Event()

    def hanging(real: Any) -> Any:
        def read(settings: Settings) -> Any:
            reached.set()
            answers.wait(3 * BOUND)  # longer than all that waits below; bounded, as it can hold it
            return real(settings)

        return read

    name = f"we{uuid4().hex[:8]}"
    connector = connector_of(name)
    if what == "the loop":
        read = hanging(db.connection_kwargs)
        monkeypatch.setattr(operator_request_process, "connection_kwargs", read)
    else:
        monkeypatch.setattr(rebuild_index, "OpenSearchClient", hanging(OpenSearchClient))
    number = await site.ask(REBUILD)
    try:
        async with composed(site.settings(), connectors=(connector,)):
            assert await asyncio.to_thread(reached.wait, BOUND)
            await synced(site.url, name)
            assert not answers.is_set()
        # And it stopped, with the file still not read.
        state = "queued" if what == "the loop" else "running"
        assert (await site.get(number)).state == state
    finally:
        answers.set()


async def test_an_ordinary_stop_lets_the_job_finish(site: Site) -> None:
    """The loop has ended long before."""
    kind = f"wk_{uuid4().hex[:8]}"
    begun, release = asyncio.Event(), asyncio.Event()
    ended: list[bool] = []

    async def handlers(env: Env, resources: contextlib.AsyncExitStack) -> tuple[JobHandler, ...]:
        async def run(job: object) -> None:
            begun.set()
            await release.wait()

        return (JobHandler(kind, run, None),)

    async def requests(settings: Settings, stop: asyncio.Event) -> None:
        await request_steps.run(settings, stop)
        ended.append(True)
        release.set()

    job = await enqueue(site.url, kind, f"{kind}:one")
    async with composed(site.settings(), job_handlers=handlers, carry_requests=requests):
        await asyncio.wait_for(begun.wait(), BOUND)
        assert ended == []
    assert ended == [True]
    assert await state_of(site.url, job) == "succeeded"


@pytest.mark.parametrize("what", ["raises", "unreachable", "crashed"])
async def test_the_worker_works_on_without_its_requests(
    site: Site, what: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def raising(request: Request, ended: Steps) -> str | None:
        raise RuntimeError(CANARY)

    async def crashed(self: RequestLoop) -> None:
        raise RuntimeError(CANARY)

    async def unreachable(settings: Settings, stop: asyncio.Event) -> None:
        await request_steps.run(settings.model_copy(update={"database_port": 1}), stop)

    requests: Any = functools.partial(request_steps.run, carry_out=raising)
    if what == "unreachable":
        requests = unreachable
    if what == "crashed":
        monkeypatch.setattr(RequestLoop, "run", crashed)
    number = await site.ask(CHECK)
    name = f"we{uuid4().hex[:8]}"
    async with composed(site.settings(), connectors=(connector_of(name),), carry_requests=requests):
        if what == "raises":
            assert (await site.ended(number)).failed_code == "error"
        await synced(site.url, name)
    said = "".join(f"{r.getMessage()} {r.exc_text} {vars(r)}" for r in caplog.records)
    assert CANARY not in said
