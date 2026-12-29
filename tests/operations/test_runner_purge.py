"""The purge and its count, asked for by an operator (M13-22 criteria 1 to 5, 7 and 9), through the
loop of the request runner as ``brain_purge``: real PostgreSQL, object store and OpenSearch.
Synthetic data only. Barriers and states decide, no time.

Mutations: a purge without the run's lock; the window taken from a constant; the comparison with
the last count left out; the count taken without a look at its time; ``dry_run`` true for ``purge``
and false for ``count_purge``; the four hours left out."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import re
import signal
import threading
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from brain.config import Settings
from brain.core import operator_request_loop, operator_request_process, service_identities
from brain.core.catalog.purge import CLASSES
from brain.core.content_store import ContentStoreUnavailable
from brain.core.job_types import utc_now
from brain.core.operator_requests import Request
from brain.core.s3_content_store import S3ContentStore
from brain.operations import identity_commands, purge, purge_run
from brain.operations.database_grants_policy import Role
from brain.testing import services
from brain.testing.postgres import with_database
from tests.core.mirror_removal_support import HeldRemoval, lock_taken, mirror_of
from tests.core.operator_request_support import ASKER, PERSON, insert, put, update
from tests.operations.database_role_support import RoleSet, execute, granted_database, role_set
from tests.operations.purge_support import WINDOW, PurgeWorld, purge_world
from tests.operations.runner_support import (
    BOUND,
    CANARY,
    COUNT,
    PURGE,
    Site,
    purge_site,
    report,
    site_on,
    until,
)
from tests.operations.test_purge import A_ONE, A_TWO, B_ONE, cut, filled
from tests.operations.test_purge_command import command, due

pytestmark = pytest.mark.anyio

SECONDS = int(WINDOW.total_seconds())
OWN_TABLES = ("operator_requests",)
NOBODY = "http://127.0.0.1:1"  # nobody listens there


@pytest.fixture(scope="module")
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
async def world(roles: RoleSet, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    with granted_database(roles) as url:
        async with purge_world(url, tmp_path) as made:
            yield made


@pytest.fixture
async def site(world: PurgeWorld, roles: RoleSet, tmp_path: Path) -> Site:
    return await purge_site(world, roles, tmp_path / "runner")


async def everything(world: PurgeWorld) -> dict[str, Any]:
    """Every store, without the queue."""
    found = await world.everything()
    for name in OWN_TABLES:
        del found["tables"][name]
    return found


async def record(world: PurgeWorld) -> list[tuple[Any, ...]]:
    return await world.rows("SELECT to_jsonb(p) FROM purge_record p")


@contextlib.asynccontextmanager
async def copied(world: PurgeWorld) -> AsyncIterator[str]:
    """A second database with the rows of the world's, which has no connection any more."""
    for rig in (world.hold.rig, world.hold.other):
        await rig.pool.close()
    base, name = services.database_url(), f"brain_test_{uuid4().hex[:16]}"
    old = psycopg.conninfo.conninfo_to_dict(world.url)["dbname"]
    make = sql.SQL("CREATE DATABASE {} TEMPLATE {}")
    async with await psycopg.AsyncConnection.connect(base, autocommit=True) as admin:

        async def made() -> bool:  # the server ends a closed session a moment later
            try:
                await admin.execute(make.format(sql.Identifier(name), sql.Identifier(str(old))))
            except psycopg.errors.ObjectInUse:
                return False
            return True

        await until(made)
        try:
            yield with_database(base, name)
        finally:
            drop = sql.SQL("DROP DATABASE {} WITH (FORCE)")
            await admin.execute(drop.format(sql.Identifier(name)))


@dataclass
class Taken:
    """The objects and the index of a world, to put back after a purge."""

    objects: dict[str, bytes]
    documents: dict[str, dict[str, dict[str, Any]]]
    indexes: dict[str, Any]


async def taken(world: PurgeWorld) -> Taken:
    documents = await world.documents()
    made = {name: (await world.call("GET", f"/{name}")).json()[name] for name in documents}
    return Taken(world.objects(), documents, made)


async def put_back(world: PurgeWorld, was: Taken) -> None:
    """Each index is made anew: a deleted document would keep its version."""
    for key, data in was.objects.items():
        world.client.put_object(Bucket=world.bucket, Key=key, Body=data)
    for index, made in was.indexes.items():
        assert (await world.call("DELETE", f"/{index}")).status_code == 200
        own = ("creation_date", "provided_name", "uuid", "version")
        kept = {k: v for k, v in made["settings"]["index"].items() if k not in own}
        body = {"aliases": made["aliases"], "mappings": made["mappings"], "settings": kept}
        answer = await world.call("PUT", f"/{index}", body)
        assert answer.status_code == 200, answer.text
        for name, document in was.documents[index].items():
            answer = await world.call("PUT", f"/{index}/_doc/{name}", document)
            assert answer.status_code == 201, answer.text


_MADE = re.compile(
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:.]{8,15}\+00"
)


def beside(found: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    """``found`` with a mark for each id and time that a run has made: not there before it."""
    known = set(_MADE.findall(json.dumps(before["tables"])))

    def marked(row: str) -> str:
        return _MADE.sub(lambda match: match[0] if match[0] in known else "made", row)

    shown = {name: sorted(map(marked, rows)) for name, rows in found["tables"].items()}
    return {**found, "tables": shown}


async def in_the_process(site: Site, number: int) -> Request:
    with site.process() as runner:
        found = await site.ended(number)
        runner.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(runner.wait) == 0
    assert "InsufficientPrivilege" not in runner.output()
    return found


async def test_the_process_leaves_what_the_command_leaves(
    world: PurgeWorld, roles: RoleSet, tmp_path: Path
) -> None:
    """The command over the one half of a copy, the runner's process over the other."""
    await due(world)
    mirrors = world.fields["git_mirror_dir"]
    mirror_of(mirrors, world.source(other=True), "r1")
    site = await purge_site(world, roles, tmp_path / "runner")
    was = await taken(world)
    before = await everything(world)
    async with copied(world) as url:
        _, planned, _ = await command(world, "--dry-run", "--json")
        code, done, _ = await command(world, "--json")
        assert code == 0
        after = await everything(world)
        assert after != before

        world.url = url
        await put_back(world, was)
        mirror_of(mirrors, world.source(other=True), "r1")
        assert await everything(world) == before
        site = site_on(url, roles, tmp_path / "copy", world.fields)
        count = await site.ask(COUNT)
        counted = await in_the_process(site, count)
        assert await everything(world) == before
        assert await record(world) == []  # written by a purge alone
        purged = await in_the_process(site, await site.ask(PURGE))
        assert purged.state == "done", purged.result
        assert beside(await everything(world), before) == beside(after, before)
        assert len(await record(world)) == 1
    plan, total = json.loads(planned), json.loads(done)
    assert (plan.pop("dry_run"), plan.pop("stopped")) == (True, [])
    assert (total.pop("dry_run"), total.pop("stopped")) == (False, [])
    assert all(plan[name] > 0 for name in CLASSES)
    assert total["mirrors"] == 1
    assert report(counted) == ("done", None, {"window_seconds": SECONDS, "due": plan})
    assert report(purged) == (
        *("done", None),
        {"window_seconds": SECONDS, "totals": total, "stopped": [], "stopped_more": 0},
    )


# --- what an operator sees refused ----------------------------------------------------------------


async def one_due(world: PurgeWorld) -> None:
    """Two items of a retired collection, one with the canary, beside others that stay."""
    await filled(world, canary=A_ONE)
    await cut(world, "retired", A_ONE)
    await world.expire()


async def finishes(world: PurgeWorld) -> None:
    """The next run ends as an undisturbed one: nothing is left of what was due, all else is
    there, and there is nothing more to do."""
    await world.clean()
    assert await world.traces() == []
    for item in (A_ONE, A_TWO):
        assert await world.hold.deleted(item)
        assert await world.documents_of(item) == 0
    assert await world.documents_of(B_ONE)
    after = await everything(world)
    assert not any((await world.clean()).totals.values())
    assert await everything(world) == after


def refused(request: Request) -> str | None:
    """The code of a purge that did nothing."""
    outcome, code, shown = report(request)
    assert (request.state, outcome, shown) == ("failed", "failed", None)
    assert request.failed_code == code
    return code


async def test_each_refusal_leaves_everything(
    world: PurgeWorld, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await one_due(world)
    before = await everything(world)

    async def purged(**changed: Any) -> Request:
        (found,) = await site.carried(await site.ask(PURGE), **changed)
        assert await everything(world) == before
        return found

    # No window: for the count too.
    (count,) = await site.carried(await site.ask(COUNT), purge_retention_seconds=None)
    assert refused(count) == "no_window"
    assert refused(await purged(purge_retention_seconds=None)) == "no_window"

    # No count at all, one that failed, and one that was done without a window in its report.
    assert refused(await purged()) == "not_counted"
    async with site.connect() as conn:
        given: dict[str, Any] = {"performer": "runner", "steps": [COUNT], "needs_person": False}
        await put(conn, "failed", **given)
        await put(conn, "done", **given)
    assert refused(await purged()) == "not_counted"

    # One that ended after the person had confirmed the purge.
    assert (await site.counted())["retired"] == 2
    async with site.connect() as conn:
        number = await insert(conn, asked="2 hours", performer="runner", steps=[PURGE])
        confirmed = "state = 'queued', decided_by = %s, decided_at = now() - interval '1 hour'"
        await update(conn, number, confirmed, PERSON)
    (found,) = await site.carried(number)
    assert refused(found) == "not_counted"
    assert await everything(world) == before

    # The last count had another window than this process has now.
    longer = SECONDS + 86_400
    (count,) = await site.carried(await site.ask(COUNT), purge_retention_seconds=longer)
    assert report(count)[2]["window_seconds"] == longer
    assert refused(await purged()) == "window_changed"

    # The clocks differ: for the count too.
    due = await site.counted()
    assert due["retired"] == 2
    with monkeypatch.context() as patched:
        ahead = functools.partial(purge.execute, clock=lambda: utc_now() + timedelta(hours=1))
        patched.setattr(purge, "execute", ahead)
        (count,) = await site.carried(await site.ask(COUNT))
        assert refused(count) == "clocks_differ"
        assert refused(await purged()) == "clocks_differ"

    # Another purge is at work: a count goes on beside it.
    async with site.connect() as conn, purge._alone(conn):
        assert refused(await purged()) == "busy"
        assert await site.counted() == due
    assert await record(world) == []

    (found,) = await site.carried(await site.ask(PURGE))  # and nothing else was in its way
    assert (found.state, report(found)[2]["totals"]["retired"]) == ("done", 2)
    await finishes(world)


async def test_nothing_without_a_person(world: PurgeWorld, site: Site) -> None:
    """Whatever the row says: the loop works it out again, and goes on with the next one."""
    await one_due(world)
    await site.counted()
    before = await everything(world)
    asked = [
        await site.ask(PURGE, needs_person=False),
        await site.ask({**PURGE, "window_seconds": SECONDS}),
        await site.ask(PURGE, performer="runner", source_id=world.source()),
        await site.ask(COUNT),
    ]
    found = await site.carried(*asked)
    assert [each.failed_code for each in found] == ["not_confirmed", "invalid", "invalid", None]
    assert await everything(world) == before
    assert await record(world) == []


async def test_a_step_that_stops(
    world: PurgeWorld, site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await one_due(world)
    await site.counted()
    await world.rows(
        "CREATE FUNCTION fails() RETURNS trigger LANGUAGE plpgsql AS "
        f"$$ BEGIN RAISE EXCEPTION '{CANARY}'; END $$"
    )
    await world.rows(
        "CREATE TRIGGER fails BEFORE DELETE ON asset_revisions EXECUTE FUNCTION fails()"
    )
    keys = list(world.objects())
    (found,) = await site.carried(await site.ask(PURGE))
    assert (found.state, found.failed_code) == ("failed", "incomplete")
    outcome, code, shown = report(found)
    assert (outcome, code, shown["stopped_more"]) == ("failed", "incomplete", 0)
    problem = {"step": "items", "state": "failed", "error_type": "RaiseException"}
    assert shown["stopped"] == [{**problem, "source_id": str(world.source())}]
    assert shown["totals"]["retired"] == 0
    said = json.dumps(found.result) + "".join(
        f"{r.getMessage()} {r.exc_text} {vars(r)}" for r in caplog.records
    )
    for canary in (CANARY, *keys, *(key.rsplit("/", 1)[-1] for key in keys)):
        assert canary not in said
    await world.rows("DROP TRIGGER fails ON asset_revisions")
    await finishes(world)


async def test_a_store_or_an_index_that_does_not_answer(
    world: PurgeWorld, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the steps of a purge report themselves makes it incomplete; the rest is unavailable."""
    await one_due(world)
    due = await site.counted(content_store_endpoint=NOBODY, search_url=NOBODY)
    assert due["retired"] == 2  # a count reads the catalog alone
    (found,) = await site.carried(await site.ask(PURGE), search_url=NOBODY)
    assert found.failed_code == "incomplete"
    assert {each["step"] for each in report(found)[2]["stopped"]} == {"indexes", "items"}
    (found,) = await site.carried(await site.ask(PURGE), content_store_endpoint=NOBODY)
    assert found.failed_code == "incomplete"
    (stopped,) = report(found)[2]["stopped"]
    assert (stopped["step"], stopped["error_type"]) == ("blobs", "ContentStoreUnavailable")

    async def away(*_: object, **__: object) -> None:
        raise ContentStoreUnavailable

    with monkeypatch.context() as patched:
        patched.setattr(purge, "execute", away)
        (found,) = await site.carried(await site.ask(PURGE))
    outcome = ("unknown", "unavailable", None)
    assert (found.failed_code, report(found)) == ("unavailable", outcome)
    await finishes(world)


async def test_no_more_than_fifty_steps_are_shown(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    problems = [purge_run.Problem(f"s{n}", "IndexBusy", True, None) for n in range(53)]

    async def many(settings: Settings, *, dry_run: bool) -> purge_run.Report:
        return purge_run.Report(problems=problems)

    await site.counted()
    monkeypatch.setattr(purge, "execute", many)
    (found,) = await site.carried(await site.ask(PURGE))
    shown = report(found)[2]
    assert shown["stopped"] == [each.fields() for each in problems[:50]]
    assert shown["stopped_more"] == 3


# --- in whose name --------------------------------------------------------------------------------


async def test_whoever_confirmed_it_may_still_act(world: PurgeWorld, site: Site) -> None:
    await one_due(world)
    await site.counted()
    number = await site.ask(PURGE)
    await site.disable(PERSON)
    before = await everything(world)
    (found,) = await site.carried(number)
    assert found.failed_code == "not_allowed"
    assert await everything(world) == before

    async with site.connect() as conn:  # and the asker alone does not matter to it
        await service_identities.set_enabled(conn, PERSON, True)
    await site.disable(ASKER)
    count, found = await site.carried(await site.ask(COUNT), await site.ask(PURGE))
    assert count.failed_code == "not_allowed"  # it needs nobody: whoever asked for it acts
    assert found.state == "done", found.result
    await finishes(world)


# --- stopping -------------------------------------------------------------------------------------


class Held:
    """One blob of a purge, held before its object goes or after it: its row is there."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
        self.reached, self.go = asyncio.Event(), asyncio.Event()
        self.ended: list[str] = []
        real = S3ContentStore.delete

        async def delete(store: S3ContentStore, *given: Any, **named: Any) -> Any:
            if self.reached.is_set():
                return await real(store, *given, **named)
            if where == "after":
                await real(store, *given, **named)
            self.reached.set()
            try:
                await self.go.wait()
            except asyncio.CancelledError:
                self.ended.append("cancelled")
                raise
            if where == "before":
                await real(store, *given, **named)

        monkeypatch.setattr(S3ContentStore, "delete", delete)

    async def __call__(self) -> None:
        await asyncio.wait_for(self.reached.wait(), BOUND)


@pytest.fixture
def often(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loop looks at its lease all the time."""
    monkeypatch.setattr(operator_request_loop, "EXTEND_SECONDS", 0.02)
    monkeypatch.setattr(operator_request_loop, "RETRY_SECONDS", 0.02)


class Clock:
    """The loop's own. It moves only when the test moves it, so a slow machine costs no lease."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        loop = functools.partial(operator_request_loop.RequestLoop, clock=self)
        monkeypatch.setattr(operator_request_process, "RequestLoop", loop)

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("where", ["before", "after"])
async def test_a_stop_during_a_purge(
    world: PurgeWorld, site: Site, where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await one_due(world)
    await site.counted()
    held = Held(monkeypatch, where)
    number, waiting = await site.ask(PURGE), await site.ask(COUNT)
    async with site.loop() as stop:
        await held()
        with pytest.raises(purge.Refused, match=purge.RUNNING):
            await world.purge()  # the command, while the runner's is at work
        stop.set()
    found = await site.get(number)
    assert (found.failed_code, report(found)) == ("stopped", ("unknown", "stopped", None))
    assert (await site.get(waiting)).state == "queued"
    assert held.ended == ["cancelled"]
    await finishes(world)


async def test_four_hours_for_one_request(
    world: PurgeWorld, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And the next one is carried out."""
    await one_due(world)
    await site.counted()
    held = Held(monkeypatch, "before")
    limits: list[asyncio.Event] = []  # of each request

    async def sleep(seconds: float) -> None:
        if seconds == 4 * 3600:
            limits.append(asyncio.Event())
            await limits[-1].wait()
        else:
            await asyncio.sleep(seconds)

    number, waiting = await site.ask(PURGE), await site.ask(COUNT)
    async with site.loop(sleep=sleep):
        await held()
        assert (await site.get(number)).state == "running"
        limits[0].set()
        found = await site.ended(number)
        assert (found.failed_code, report(found)) == ("stopped", ("unknown", "stopped", None))
        assert held.ended == ["cancelled"]
        assert (await site.ended(waiting)).state == "done"
    assert len(limits) == 2
    await finishes(world)


@pytest.mark.usefixtures("often")
@pytest.mark.parametrize("how", ["disabled", "nobody can look"])
async def test_a_purge_whose_person_may_not_act_any_more(
    world: PurgeWorld, site: Site, roles: RoleSet, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await one_due(world)
    await site.counted()
    held, clock = Held(monkeypatch, "after"), Clock(monkeypatch)
    number = await site.ask(PURGE)
    async with site.loop():
        await held()
        if how == "disabled":
            await site.disable(PERSON)
        else:
            with psycopg.connect(site.url, autocommit=True) as conn:
                execute(conn, "REVOKE SELECT ON service_identities FROM {}", roles.role(Role.PURGE))
            assert (await site.get(number)).state == "running"
            clock.now += 86_400.0  # its lease is over
        found = await site.ended(number)
    code = "not_allowed" if how == "disabled" else "unavailable"
    assert (found.failed_code, report(found)) == (code, ("unknown", code, None))
    assert held.ended == ["cancelled"]
    await finishes(world)


@pytest.mark.usefixtures("often")
async def test_a_person_disabled_and_enabled_again_leaves_nothing_in_the_queue(
    world: PurgeWorld, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """How a confirmed purge is stopped (``docs/work/M13-33.md``, amendment of 2026-12-25): the
    one held between two of its steps and the one still queued, neither goes on."""
    monkeypatch.setattr(operator_request_loop, "EVERY_SECONDS", 0.05)
    await one_due(world)
    await site.counted()
    held = Held(monkeypatch, "after")
    number, waiting = await site.ask(PURGE), await site.ask(PURGE)
    async with site.loop():
        await held()
        left = await everything(world)
        async with site.connect() as conn:
            await identity_commands.disable(conn, PERSON)
            await identity_commands.enable(conn, PERSON, {PERSON})

        async def cancelled() -> bool:
            return held.ended == ["cancelled"]

        await until(cancelled)
        later = await site.ended(await site.ask(COUNT))  # the loop has looked at the queue again
        assert later.state == "done"
        assert await everything(world) == left
    for request in (number, waiting):
        # ``lost`` when the command ended it; ``failed`` when the runner saw first that the person
        # was off, or that its own lease was gone.
        found = await site.get(request)
        ways = (("lost", None), ("failed", "not_allowed"), ("failed", "stopped"))
        assert (found.state, found.failed_code) in ways
    await finishes(world)


@pytest.mark.usefixtures("often")
async def test_the_connections_of_a_purge(
    world: PurgeWorld, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three at most, as ``deploy/README.md`` says: the run's own with its lock, that of its step,
    and one that keeps the lease. All three are there while a step works and the loop looks."""
    await one_due(world)
    await site.counted()
    held = Held(monkeypatch, "before")
    made: list[psycopg.AsyncConnection[Any]] = []
    most = 0
    real = psycopg.AsyncConnection.connect

    async def connect(*given: Any, **named: Any) -> Any:
        nonlocal most
        conn = await real(*given, **named)
        if conn.info.user == user:
            made.append(conn)
            most = max(most, sum(not each.closed for each in made))
        return conn

    user = str(site.fields["database_user"])
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", connect)
    number = await site.ask(PURGE)

    async def three() -> bool:
        found = await site.rows("SELECT count(*) FROM pg_stat_activity WHERE usename = %s", user)
        return found == [(3,)]

    async with site.loop():
        await held()
        async with site.connect() as conn, conn.transaction():
            await conn.execute("LOCK TABLE service_identities")  # the loop's look waits
            await until(three)
        held.go.set()
        assert (await site.ended(number)).state == "done"
    assert most == 3


# --- the deletion of a mirror ---------------------------------------------------------------------


@pytest.fixture
def removal(monkeypatch: pytest.MonkeyPatch) -> Iterator[HeldRemoval]:
    made = HeldRemoval(monkeypatch)
    yield made
    made.go.set()


@pytest.mark.usefixtures("often")
async def test_a_long_deletion_costs_no_lease(
    world: PurgeWorld, site: Site, removal: HeldRemoval, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, source = Path(world.fields["git_mirror_dir"]), world.source()
    folder = mirror_of(root, source, "r1")
    await world.remove_source()
    await world.expire()
    await site.counted()
    clock = Clock(monkeypatch)
    number = await site.ask(PURGE)

    async def lease() -> Any:
        ((until_then,),) = await site.rows(
            "SELECT lease_until FROM operator_requests WHERE number = %s", number
        )
        return until_then

    async with site.loop(), removal.let_go_at_the_end():
        assert await asyncio.to_thread(removal.reached.wait, BOUND)
        assert threading.main_thread() not in removal.threads
        for _ in range(3):  # each time to the last second of the lease
            for _ in range(2):  # the first one can have begun before the clock moved
                was = await lease()

                async def extended(was: Any = was) -> bool:
                    return bool(await lease() > was)

                await until(extended)
            clock.now += operator_request_loop.LEASE_SECONDS - 1
        assert await lock_taken(root, source, "r1")
        assert (await site.get(number)).state == "running"
        removal.go.set()
        found = await site.ended(number)
    assert found.state == "done", found.result
    assert report(found)[2]["totals"]["mirrors"] == 1
    assert not folder.exists()


async def test_a_stop_waits_for_the_deletion_of_a_mirror(
    world: PurgeWorld, site: Site, removal: HeldRemoval
) -> None:
    root, source = Path(world.fields["git_mirror_dir"]), world.source()
    folder = mirror_of(root, source, "r1")
    await world.remove_source()
    await world.expire()
    await site.counted()
    number = await site.ask(PURGE)
    async with site.loop() as stop, removal.let_go_at_the_end():
        assert await asyncio.to_thread(removal.reached.wait, BOUND)
        stop.set()
        for _ in range(50):
            await asyncio.sleep(0)
        assert await lock_taken(root, source, "r1")
        assert (await site.get(number)).state == "running"
        removal.go.set()
    assert (await site.get(number)).failed_code == "stopped"
    assert not folder.exists()
    assert not await lock_taken(root, source, "r1")
    await world.clean()
    assert not any((await world.clean()).totals.values())
