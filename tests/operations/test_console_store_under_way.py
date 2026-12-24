"""A credential that is still being stored reaches no address it was not typed for (M12-62), also
when the store's database session, and with it the lock of the source's row, is gone. Real
PostgreSQL and a real directory; events, never a sleep, choose the moments. Every credential here
is made up."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog.source_removal import remove
from brain.core.db import Database
from brain.core.secret_binding_policy import config_digest
from brain.operations import console_reads, onboard
from brain.operations.onboard_definition import Definition
from brain.testing.freezing_proxy import FreezingProxy, freezing_proxy
from tests.api.read_support import CountingFactory, pool_settings
from tests.operations.console_support import own
from tests.operations.console_write_support import ENTERED, VALUE, Bench, BlockedCall, until

pytestmark = pytest.mark.anyio
A = {**ENTERED, "url": "https://a.invalid"}
B = {**ENTERED, "url": "https://b.invalid"}
FOR_A = "synthetic-typed-for-a"

_THE_STORES_SESSION = (
    "SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity"
    " WHERE datname = current_database() AND state = 'idle in transaction'"
)


async def end_session(bench: Bench) -> None:
    """End the one session that is idle in a transaction, the store's; its lock is gone then."""
    assert await bench.rows(_THE_STORES_SESSION) == [(True,)]


async def by_the_command(bench: Bench, source: dict[str, Any], url: str = B["url"]) -> None:
    """Change the address and bind the credential with the command's own functions."""
    source_id = UUID(source["id"])
    config = {"token_ref": own(source_id), "url": url}
    given = Definition(source["name"], bench.type, config, None, None)
    await onboard.update(bench.conn, source_id, given, bench.settings, [bench.type])
    digest = config_digest(bench.type, config)
    names = [own(source_id)]
    await onboard.bind(
        bench.conn, source_id, names, expected_digest=digest, settings=bench.settings
    )


async def storing(bench: Bench, source: dict[str, Any], value: str = FOR_A) -> int:
    """The status of a store of ``value``."""
    body = {"expected_digest": source["settings_digest"], "value": value}
    return (await bench.send("PUT", f"/{source['id']}/credentials/token", body)).status_code


async def edit(bench: Bench, source: dict[str, Any]) -> int:
    return (await bench.send("PUT", f"/{source['id']}", bench.edit(source, B))).status_code


async def approval(bench: Bench, source: dict[str, Any]) -> int:
    body = {"expected_digest": source["settings_digest"], "references": ["console:token"]}
    return (await bench.send("POST", f"/{source['id']}/approve", body)).status_code


def short(bench: Bench, monkeypatch: pytest.MonkeyPatch, **changes: Any) -> Bench:
    """The same with time-outs that a test can wait for."""
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 0.3)
    return bench.rebuilt(operator_timeout_seconds=1, **changes)


async def idle(bench: Bench) -> None:
    """Every connection of the app is back: no store is under way in it."""
    await until(lambda: bench.console.connections.active == 0)


# --- criterion 1: the session ends before the file is synced --------------------------------------


@pytest.mark.parametrize("older", [True, False], ids=["an older one", "none before"])
@pytest.mark.parametrize("change", ["changed", "removed"])
async def test_a_store_that_lost_its_session_before_the_sync_puts_nothing_in_place(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, change: str, older: bool
) -> None:
    source = await (bench.ready if older else bench.add)("wiki", A)
    blocked = BlockedCall(monkeypatch, "fsync")
    request = asyncio.create_task(storing(bench, source))
    try:
        await until(blocked.entered.is_set)
        await end_session(bench)
        if change == "changed":
            await by_the_command(bench, source)
        else:
            assert await remove(bench.conn, UUID(source["id"]))
    finally:
        blocked.release()
    status = await request
    await idle(bench)
    assert bench.files() == ([bench.file(source).name] if older else [])
    if older:
        assert bench.file(source).read_text() == VALUE
    assert status == 409  # a store that failed


@asynccontextmanager
async def behind_a_proxy(
    bench: Bench, base: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[FreezingProxy, CountingFactory, Bench]]:
    """The app with the pool it has in production, of one connection, behind a proxy."""
    base.mkdir()
    async with freezing_proxy(bench.url) as (proxy, proxied):
        database = Database(pool_settings(proxied, base))
        await database.open()
        try:
            factory = CountingFactory(database.connection)
            yield proxy, factory, short(bench, monkeypatch, connections=factory)
        finally:
            proxy.thaw()
            await database.close()


async def test_a_store_on_a_frozen_path_puts_nothing_in_place(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The console does not learn that the session has ended until the path is back. Then the pool
    of one has its connection again (M12-64), and the same app edits and stores."""
    source = await bench.ready("wiki", A)
    async with behind_a_proxy(bench, tmp_path / "pool", monkeypatch) as (proxy, factory, used):
        blocked = BlockedCall(monkeypatch, "fsync")
        try:
            request = asyncio.create_task(storing(used, source))
            await until(blocked.entered.is_set)
            proxy.freeze()
            await end_session(bench)
            await by_the_command(bench, source)
        finally:
            blocked.release()
        assert await request == 503  # its time is up; the kept task still waits
        assert factory.open == 1
        proxy.thaw()  # the server's close is passed on
        await until(lambda: factory.open == 0)
        assert bench.files() == [bench.file(source).name]
        assert bench.file(source).read_text() == VALUE
        changed = await bench.detail(source)
        assert await edit(used, changed) == 200
        assert await storing(used, changed, "synthetic-later") == 200
        assert bench.file(source).read_text() == "synthetic-later"


# --- criterion 2: the session ends while the file is renamed --------------------------------------


@pytest.mark.parametrize("ending", ["renamed", "not renamed"])
async def test_edit_and_approval_wait_for_a_store_that_hangs_in_its_rename(
    bench: Bench,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    ending: str,
) -> None:
    source = await bench.ready("wiki", A, on=True)
    app = short(bench, monkeypatch)
    blocked = BlockedCall(monkeypatch, "rename")
    try:
        assert await storing(app, source) == 503
        await end_session(bench)
        before = await bench.everything()
        with caplog.at_level(logging.INFO, "brain.operations"):
            assert await edit(app, source) == 503
            assert await approval(app, source) == 503
        assert await bench.everything() == before
        said = [(each.name, each.getMessage()) for each in caplog.records]
        assert not [each for each in said if each[0] == "brain.operations.onboard"]
        # Everything else goes on: the reads, a sync, and the emergency stop.
        assert (await app.detail(source))["state"] == "on"
        assert (await app.send("GET", "")).status_code == 200
        assert (await app.send("POST", f"/{source['id']}/sync", {})).status_code == 202
        assert (await app.post(source, "disable"))["source"]["state"] == "off"
        if ending == "not renamed":
            blocked.fail()
    finally:
        blocked.release()
    await idle(app)
    late = FOR_A if ending == "renamed" else VALUE
    assert bench.file(source).read_text() == late
    assert bench.files() == [bench.file(source).name]
    assert await approval(app, source) == 200
    assert await edit(app, source) == 200
    changed = await app.detail(source)
    await app.approve(await app.store(changed, "synthetic-typed-for-b"))
    assert await bench.job_reads(source) == "synthetic-typed-for-b"


async def test_a_source_is_removed_while_its_store_hangs_in_the_rename(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", A)
    app = short(bench, monkeypatch)
    blocked = BlockedCall(monkeypatch, "rename")
    try:
        assert await storing(app, source) == 503
        await end_session(bench)
        removed = (await app.ok("DELETE", f"/{source['id']}"))["source"]
        assert (removed["state"], removed["credentials_left"]) == ("removed", True)
    finally:
        blocked.release()
    await idle(app)
    assert (await app.ok("DELETE", f"/{source['id']}"))["source"]["credentials_left"] is False
    assert bench.files() == []
