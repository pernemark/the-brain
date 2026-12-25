"""``python -m brain.operations.request_runner`` as a process (M13-22 criteria 1, 5, 6, 7 and 11),
as the login of ``brain_purge``: its start with nothing there, its stop, its end while a deletion
hangs, and a kill. Real PostgreSQL, object store and OpenSearch, synthetic data only. Barriers and
states decide, no time.

Mutations: the store built at the start; the lock of a mirror given back before its deletion has
ended."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import signal
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from brain.config import Settings
from brain.core import operator_request_loop
from brain.core.migrate import upgrade
from brain.core.operator_request_loop import RequestLoop
from brain.core.s3_content_store import S3ContentStore
from brain.operations import database_roles, request_runner
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from brain.testing.postgres import MIGRATIONS, with_database
from tests.core.conftest import S3Env, s3_env  # noqa: F401
from tests.core.content_check_support import Bench, bench_on
from tests.core.content_store_support import new_bucket_name, raw_client
from tests.core.mirror_removal_support import lock_taken, mirror_of
from tests.operations.database_role_support import RoleSet, granted_database, role_set
from tests.operations.purge_support import CANARY, PurgeWorld, purge_world
from tests.operations.runner_support import (
    BOUND,
    BUCKET,
    CHECK,
    COUNT,
    PURGE,
    Site,
    purge_site,
    repair,
    report,
    site_on,
    until,
)
from tests.operations.test_purge import A_ONE, cut, filled

pytestmark = pytest.mark.anyio

LAUNCHER = "tests.operations.runner_launcher"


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


@pytest.fixture
async def bench(roles: RoleSet, s3_env: S3Env) -> AsyncIterator[Bench]:  # noqa: F811
    async with bench_on(s3_env) as made:
        assert database_roles.execute("apply", roles.prefix, conninfo=made.url) == []
        yield made


@pytest.fixture
async def bucket_site(bench: Bench, roles: RoleSet, tmp_path: Path) -> Site:
    fields = {
        "content_store_endpoint": bench.endpoint,
        "content_store_bucket": bench.bucket,
        "content_store_region": "us-east-1",
    }
    made = site_on(bench.url, roles, tmp_path / "runner", fields)
    await made.identities()
    return made


def events(said: str) -> list[str]:
    return [json.loads(line)["msg"] for line in said.splitlines() if line.startswith("{")]


# --- what it does --------------------------------------------------------------------------------


async def test_the_actions_of_the_bucket_in_the_process(bench: Bench, bucket_site: Site) -> None:
    """At ``DEBUG`` no record names an object, a hash, the bucket or a secret."""
    site = bucket_site
    await bench.blobs(2)
    await bench.rows_only(2)
    bench.objects_only(2)
    hashes = bench.objects() | await bench.hashes()
    dry = (await bench.check(dry_run=True)).counts.shown()
    after = {**dry, "objects": 4, "rows": 4, "adopted": 0, "lost_unused": 0}
    asked = [  # what a person has confirmed goes first
        (await site.ask(repair()), {"counts": dry, "refused": []}),
        (await site.ask(CHECK), {"counts": after, "refused": []}),
        (await site.ask(BUCKET), None),
    ]
    with site.process(BRAIN_LOG_LEVEL="DEBUG") as runner:
        for number, shown in asked:
            found = await site.ended(number)
            assert (found.state, report(found)) == ("done", ("done", None, shown)), found.result
        runner.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(runner.wait) == 0
    await bench.agree()
    said = runner.output()
    assert "request_runner_started" in events(said)
    assert events(said)[-2:] == ["request_runner_stopping", "request_runner_stopped"]
    assert not [each for each in (*hashes, bench.bucket, "InsufficientPrivilege") if each in said]


# --- it starts with nothing there ----------------------------------------------------------------


async def test_it_waits_for_what_comes_later(roles: RoleSet, tmp_path: Path) -> None:
    """No database, no credentials of a store, no bucket, no window and no index: it starts, and
    works as soon as it can."""
    base, name = services.database_url(), f"brain_test_{uuid4().hex[:16]}"
    url, bucket = with_database(base, name), new_bucket_name()
    fields = {
        "content_store_endpoint": services.require(services.S3_ENDPOINT),
        "content_store_bucket": bucket,
    }
    site = site_on(url, roles, tmp_path / "runner", fields)
    key = site.directory / "content_store_access_key"
    value = key.read_text()
    key.unlink()
    identifier = sql.Identifier(name)
    client = raw_client(
        fields["content_store_endpoint"], value.strip(), services.require(services.S3_SECRET_KEY)
    )

    def buckets() -> set[str]:
        return {each["Name"] for each in client.list_buckets()["Buckets"]}

    async with await psycopg.AsyncConnection.connect(base, autocommit=True) as admin:
        try:
            with site.process(LAUNCHER, "often", str(site.directory)) as runner:
                await asyncio.to_thread(runner.wait_for_text, '"step": "take"', BOUND)
                await admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
                await asyncio.to_thread(upgrade, MIGRATIONS, url)
                apply = functools.partial(database_roles.execute, "apply", roles.prefix)
                assert await asyncio.to_thread(apply, conninfo=url) == []
                await site.identities()
                found = await site.ended(await site.ask(COUNT))
                assert found.failed_code == "no_window"
                found = await site.ended(await site.ask(BUCKET))
                assert report(found) == ("unknown", "error", {"error_class": "MissingSecret"})
                assert bucket not in buckets()
                key.write_text(value)
                found = await site.ended(await site.ask(BUCKET))
                assert found.state == "done"
                assert bucket in buckets()
                runner.process.send_signal(signal.SIGINT)
                assert await asyncio.to_thread(runner.wait) == 0
        finally:
            if bucket in buckets():
                client.delete_bucket(Bucket=bucket)
            drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
            await admin.execute(drop.format(identifier))


async def test_no_store_and_no_index_before_a_request_needs_one(
    bucket_site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = bucket_site
    made: list[str] = []
    for owner in (S3ContentStore, OpenSearchClient, ZoektClient):
        real = owner.__init__

        def recorded(self: Any, *given: Any, _real: Any = real, **named: Any) -> None:
            made.append(type(self).__name__)
            _real(self, *given, **named)

        monkeypatch.setattr(owner, "__init__", recorded)
    monkeypatch.setattr(operator_request_loop, "EVERY_SECONDS", 0.02)
    task = asyncio.create_task(request_runner.serve(site.settings()))
    assert (await site.ended(await site.ask(COUNT))).failed_code == "no_window"
    assert made == []
    assert (await site.ended(await site.ask(BUCKET))).state == "done"
    assert made == ["S3ContentStore"]
    signal.raise_signal(signal.SIGTERM)
    assert await asyncio.wait_for(task, BOUND) == 0


def test_arguments_and_settings(roles: RoleSet, tmp_path: Path) -> None:
    site = site_on(services.database_url(), roles, tmp_path / "runner", {})
    with site.process("brain.operations.request_runner", "--once") as runner:
        assert runner.wait(BOUND) == 2
    assert runner.err.read_text().strip() == request_runner.USAGE
    with site.process(BRAIN_DATABASE_PORT=CANARY) as runner:
        assert runner.wait(BOUND) == 2
    assert "database_port" in runner.err.read_text()
    assert CANARY not in runner.output()
    assert runner.out.read_text() == ""


async def test_an_error_of_the_loop_ends_the_process(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Whoever started it starts it again; nothing would be carried out else."""
    caplog.set_level(logging.DEBUG)

    async def crashed(self: RequestLoop) -> None:
        raise RuntimeError(CANARY)

    monkeypatch.setattr(RequestLoop, "run", crashed)
    assert await asyncio.wait_for(request_runner.serve(Settings()), BOUND) == 1
    records = [r for r in caplog.records if r.name == request_runner.logger.name]
    assert [r.getMessage() for r in records] == ["request_runner_started", "request_runner_crashed"]
    assert vars(records[1])["fields"] == {"error_type": "RuntimeError"}
    assert CANARY not in "".join(f"{r.getMessage()} {r.exc_text} {vars(r)}" for r in caplog.records)


# --- its end -------------------------------------------------------------------------------------


async def ended_there(site: Site, number: int, where: str, *signals: signal.Signals) -> list[str]:
    """The process, ended at its barrier; its records."""
    with site.process(LAUNCHER, where, str(site.directory)) as runner:

        async def held() -> bool:
            assert runner.process.poll() is None, runner.output()[-2000:]
            return (site.directory / "held").exists()

        await until(held)
        assert (await site.get(number)).state == "running"
        for n, each in enumerate(signals):
            if n:  # the first one was seen: two at once are one
                await asyncio.to_thread(runner.wait_for_text, "request_runner_stopping", BOUND)
            runner.process.send_signal(each)
        code = await asyncio.to_thread(runner.wait, BOUND)
    await site.gone()
    said = events(runner.output())
    assert code == {"request_runner_stopped": 0, "request_runner_left_work": 1}.get(said[-1], -9)
    return said


async def never_again(site: Site, number: int) -> None:
    """A request whose process went away is ``lost``, and nobody takes it."""
    assert (await site.get(number)).state == "running"
    await site.over(number)
    assert (await site.get(number)).state == "lost"
    (count,) = await site.carried(await site.ask(COUNT))
    assert count.state == "done"
    assert (await site.get(number)).state == "lost"


@pytest.mark.parametrize("ended", [signal.SIGTERM, signal.SIGKILL])
async def test_ended_inside_a_purge(world: PurgeWorld, site: Site, ended: signal.Signals) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "retired", A_ONE)
    await world.expire()
    await site.counted()
    number = await site.ask(PURGE)
    said = await ended_there(site, number, "blob", ended)
    if ended is signal.SIGTERM:
        assert said[-1] == "request_runner_stopped"
        found = await site.get(number)
        assert (found.failed_code, report(found)) == ("stopped", ("unknown", "stopped", None))
    else:
        await never_again(site, number)
    assert (await world.clean()).totals["blobs"] > 0
    assert await world.traces() == []
    assert not any((await world.clean()).totals.values())


@pytest.mark.parametrize("ended", [signal.SIGTERM, signal.SIGKILL])
async def test_ended_between_two_rows_of_a_repair(
    bench: Bench, bucket_site: Site, ended: signal.Signals
) -> None:
    site = bucket_site
    await bench.blobs(3)
    await bench.rows_only(2)
    bench.objects_only(2)
    before = await bench.hashes()
    number = await site.ask(repair())
    said = await ended_there(site, number, "repair", ended)
    assert len(before ^ await bench.hashes()) == 2
    if ended is signal.SIGTERM:
        assert said[-1] == "request_runner_stopped"
        assert (await site.get(number)).failed_code == "stopped"
    else:
        await site.over(number)
        assert (await site.get(number)).state == "lost"
    (found,) = await site.carried(await site.ask(repair()))
    assert found.state == "done"
    await bench.agree()


@pytest.mark.parametrize(
    ("where", "signals"),
    [
        ("mirror", (signal.SIGTERM,)),
        ("mirror twice", (signal.SIGTERM, signal.SIGTERM)),
        ("mirror", (signal.SIGKILL,)),
    ],
)
async def test_ended_while_a_mirror_goes(
    world: PurgeWorld, site: Site, where: str, signals: tuple[signal.Signals, ...]
) -> None:
    """The thread never ends, so the process leaves it behind: the mirror is there in part, and the
    next purge deletes the rest."""
    root, source = Path(world.fields["git_mirror_dir"]), world.source()
    folder = mirror_of(root, source, "r1")
    (folder / "HEAD").write_bytes(b"synthetic")
    await world.remove_source()
    await world.expire()
    await site.counted()
    number = await site.ask(PURGE)
    said = await ended_there(site, number, where, *signals)
    if signals != (signal.SIGKILL,):
        assert said[-1] == "request_runner_left_work"
    await never_again(site, number)
    assert len([each for each in folder.rglob("*") if each.is_file()]) == 1
    assert not await lock_taken(root, source, "r1")
    assert (await world.clean()).totals["mirrors"] == 1
    assert not folder.exists()
    assert not any((await world.clean()).totals.values())
