"""Storing a credential through the console (M13-6 criteria 7 and 8): what is stored, for which
settings, and that a file system that hangs never puts a file back. Real PostgreSQL and a real
directory; races use a second connection and events. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.core import source_secrets
from brain.core.catalog import secret_bindings
from brain.core.catalog.source_removal import remove
from brain.operations import console_reads, onboard_source
from brain.operations.console_answer_calc import Directory
from tests.operations.console_support import (
    LIST,
    ActiveConnections,
    Before,
    BlockedListing,
    add,
    configure,
    directories,
    own,
)
from tests.operations.console_write_support import (
    ENTERED,
    VALUE,
    Bench,
    BlockedCall,
    stated,
    until,
)
from tests.operations.onboard_support import Desk
from tests.operations.support import AConn, operator

pytestmark = pytest.mark.anyio
CHANGED = (409, "changed", None)
REPOSITORY = Path(__file__).resolve().parents[2]
A = {**ENTERED, "url": "https://a.invalid"}
B = {**ENTERED, "url": "https://b.invalid"}
PEM = "-----BEGIN SYNTHETIC-----\nAAAA\nBBBB\n-----END SYNTHETIC-----\n"


def body(source: dict[str, Any], value: Any = VALUE) -> dict[str, Any]:
    return {**stated(source), "value": value}


def path(source: dict[str, Any], field: str = "token") -> str:
    return f"/{source['id']}/credentials/{field}"


# --- criterion 7 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [VALUE, PEM, "sëcret-Ω-\U0001f511", "\x01" * 65536, " a "])
async def test_the_bytes_on_disk_are_those_sent(bench: Bench, value: str) -> None:
    source = await bench.store(await bench.add("wiki", A), value)
    assert bench.file(source).read_bytes() == value.encode()
    (told,) = source["references"]
    assert (told["name"], told["stored"]) == ("console:token", True)
    assert bench.files() == [bench.file(source).name]


@pytest.mark.parametrize("value", ["", " \n", "nul\0", "\ud800", "x" * 65537, "é" * 32769])
async def test_a_value_the_store_refuses_keeps_the_old_one(bench: Bench, value: str) -> None:
    source = await bench.store(await bench.add("wiki", A))
    found = await bench.refused("PUT", path(source), body(source, value))
    assert found == (422, "invalid", "value")
    assert bench.file(source).read_text() == VALUE


async def test_a_credential_for_other_settings_is_not_stored(bench: Bench) -> None:
    source = await bench.store(await bench.add("wiki", A))
    await bench.edited(source, B)
    assert await bench.refused("PUT", path(source), body(source, "new")) == (409, "changed", None)
    assert bench.file(source).read_text() == VALUE


async def test_only_a_field_that_the_settings_name_is_stored(bench: Bench) -> None:
    source = await bench.add("wiki", {**ENTERED, "a_ref": "placed", "b": "console:b"})
    for field in ("other", "placed", "b"):
        found = await bench.refused("PUT", path(source, field), body(source))
        assert found == (422, "invalid", "references")
    await bench.ok("DELETE", f"/{source['id']}")
    assert await bench.refused("PUT", path(source), body(source)) == (409, "removed", None)
    assert bench.files() == []


@pytest.mark.parametrize("fault", ["unset", "missing", "unreadable", "read-only"])
async def test_without_a_usable_directory_nothing_is_stored(
    bench: Bench, fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", A)
    used = bench
    if fault == "unset":
        used = bench.rebuilt(source_secrets_dir=None)
    elif fault == "missing":
        used = bench.rebuilt(source_secrets_dir=bench.entered / "absent")
    else:
        # The tests may run as root, for whom no mode is read-only: the call fails instead.
        def refuse(*_: Any, **__: Any) -> Any:
            raise PermissionError("synthetic")

        monkeypatch.setattr("os.listdir" if fault == "unreadable" else "os.rename", refuse)
    calls: list[Any] = []
    real = source_secrets.store

    def counted(*args: Any) -> Any:
        calls.append(args)
        return real(*args)

    monkeypatch.setattr(source_secrets, "store", counted)
    found = await used.refused("PUT", path(source), body(source))
    assert found == (409, "credential_entry_off", None)
    assert len(calls) == (fault == "read-only")
    monkeypatch.undo()
    assert bench.files() == []


async def test_a_new_value_needs_no_new_approval(bench: Bench) -> None:
    source = await bench.add("wiki", A)
    source = await bench.store(source)
    assert await bench.job_reads(source) is None  # stored, and not approved
    source = await bench.approve(source)
    assert await bench.job_reads(source) == VALUE
    found = await bench.store(source, "rotated")
    assert found["credential_state"] == "ready"
    assert await bench.job_reads(source) == "rotated"


@pytest.mark.parametrize("back", ["console", "command"])
async def test_an_old_approval_does_not_come_back(bench: Bench, desk: Desk, back: str) -> None:
    source = await bench.ready("wiki", A)
    edited = await bench.edited(source, B)
    assert edited["credential_state"] == "outdated"
    stored = await bench.store(edited, "for-b-only")
    assert stored["credential_state"] == "unapproved"
    if back == "console":
        await bench.edited(stored, A)
    else:
        config = {"token_ref": own(UUID(source["id"])), "url": A["url"]}
        await desk.ok("update", "wiki", desk.file("wiki", config, connector_type=bench.type))
    now = await bench.detail(source)
    assert (now["settings"], now["credential_state"]) == (A, "unapproved")
    assert await bench.job_reads(source) is None
    found = await bench.refused("POST", f"/{source['id']}/enable", stated(now))
    assert found == (409, "not_ready", None)


async def test_an_old_approval_does_not_come_back_when_the_store_does_not_end_well(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The approval goes in a commit of its own. Mutation: removed in the transaction of the
    store, it comes back with that transaction's rollback, and B's credential is read under A."""
    real = source_secrets.put_in_place

    def stores_then_fails(*args: Any) -> None:
        assert real(*args)
        raise source_secrets.SourceSecretsUnavailable("synthetic")

    def fails(*_: Any) -> None:
        raise source_secrets.SourceSecretsUnavailable("synthetic")

    source = await bench.ready("wiki", A)
    for fault in (fails, stores_then_fails):
        edited = await bench.edited(await bench.approve(source), B)
        monkeypatch.setattr(source_secrets, "put_in_place", fault)
        response = await bench.send("PUT", path(source), body(edited, "for-b-only"))
        assert response.json()["error"]["code"] == "credential_entry_off"
        monkeypatch.setattr(source_secrets, "put_in_place", real)
        # The file may be there although nobody was told so: then what is stored is another one.
        now = await bench.detail(edited)
        assert (now["source_state"] == edited["source_state"]) is (fault is fails)
        source = await bench.edited(now, A)
        assert source["credential_state"] == "unapproved"
        assert await bench.job_reads(source) is None


async def test_a_change_without_a_store_keeps_the_approval(bench: Bench) -> None:
    source = await bench.ready("wiki", A)
    await bench.edited(await bench.edited(source, B), A)
    assert await bench.job_reads(source) == VALUE


async def test_an_approval_gone_stale_between_the_steps_stops_the_store(bench: Bench) -> None:
    source = await bench.add("wiki", A)

    async def stale() -> None:
        await bench.rows(
            "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
            "VALUES (%s, %s, %s)",
            source["id"],
            "0" * 64,
            ["placed"],
        )

    seen: list[int] = []

    def wrap(conn: AConn) -> Any:
        seen.append(1)
        return Before(conn, "FOR NO KEY UPDATE", stale) if len(seen) == 2 else conn

    racing = bench.rebuilt(connections=ActiveConnections(bench.url, wrap=wrap))
    response = await racing.send("PUT", path(source), body(source))
    assert response.json()["error"]["code"] == "changed"
    assert len(seen) == 2
    assert bench.files() == []


async def nothing_stored(_: Any, source_id: UUID) -> Directory:
    return Directory(True, {source_id: source_secrets.Held({}, False)})


async def test_a_directory_that_hangs_is_found_before_the_store(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 2 holds no connection and `store` is never called. The volume worked when the row was
    looked at before it."""
    source = await bench.add("wiki", A)
    monkeypatch.setattr(console_reads.CredentialDirectory, "look", nothing_stored)
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 1.0)
    monkeypatch.setattr(source_secrets, "store", lambda *_: pytest.fail("a store was started"))
    blocked = BlockedListing(monkeypatch)
    try:
        waiting = asyncio.create_task(bench.send("PUT", path(source), body(source)))
        await until(blocked.entered.is_set)
        assert bench.console.connections.active == 0
        response = await waiting
        assert response.json()["error"]["code"] == "credential_entry_off"
    finally:
        blocked.release()


# --- criterion 8: a store that hangs --------------------------------------------------------------


def console_threads() -> int:
    return sum(t.name == console_reads.THREAD_NAME for t in threading.enumerate())


async def test_a_hung_store_keeps_its_source_locked_and_no_other(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, other = await bench.ready("wiki", A), await bench.ready("other", A)
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 0.3)
    monkeypatch.setattr(console_reads, "locked_timeout_seconds", 0.2)
    short = bench.rebuilt(operator_timeout_seconds=1)
    blocked = BlockedCall(monkeypatch, "rename")
    second = await bench.connection()
    try:
        started = time.monotonic()
        response = await short.send("PUT", path(source), body(source, "late"))
        assert response.status_code == 503
        assert time.monotonic() - started < 6
        # Its lock is still held: nobody removes or changes it, by any way.
        assert (await short.send("DELETE", f"/{source['id']}")).status_code == 503
        found = await short.send("PUT", f"/{source['id']}", bench.edit(source, B))
        assert found.status_code == 503
        await second.execute("SET lock_timeout = '300ms'")
        with pytest.raises(Exception, match="lock timeout"):
            await remove(second, UUID(source["id"]))
        # Every other source works, once a person was told that nobody can see what is stored.
        assert await short.refused("PUT", f"/{other['id']}", short.edit(other, B)) == CHANGED
        edited = await short.edited(await short.detail(other), B)
        await short.post(edited, "disable")
        gone = (await short.ok("DELETE", f"/{other['id']}"))["source"]
        assert gone["credentials_left"] is True  # the one thread is busy
        many = await asyncio.gather(
            *(short.send("PUT", path(source), body(source)) for _ in range(20))
        )
        assert {each.status_code for each in many} == {503}
        assert console_threads() == 1
        assert len(blocked.threads) == 1
        assert bench.file(source).read_text() == VALUE
    finally:
        blocked.release()
    await until(lambda: short.console.connections.active == 0)
    assert bench.file(source).read_text() == "late"
    await second.close()
    assert (await bench.ok("DELETE", f"/{source['id']}"))["source"]["credentials_left"] is False
    await bench.ok("DELETE", f"/{other['id']}")
    assert bench.files() == []


async def test_a_short_idle_time_out_of_the_database_does_not_take_the_lock(
    bench: Bench, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database ends an idle transaction after 200 ms; a store that hangs keeps its lock."""
    ((name,),) = await bench.rows("SELECT current_database()")
    await bench.rows(f"ALTER DATABASE \"{name}\" SET idle_in_transaction_session_timeout = '200ms'")
    source = await bench.ready("wiki", A)
    # The control: any other idle transaction of a new connection is ended by then.
    control = await bench.connection()
    await control.execute("BEGIN")
    blocked = BlockedCall(monkeypatch, "rename")
    storing = asyncio.create_task(bench.send("PUT", path(source), body(source, "late")))
    second = await bench.connection()
    try:
        await until(blocked.entered.is_set)
        ended = (
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
            " AND state = 'idle in transaction'"
        )
        async with asyncio.timeout(15):  # until the store's is the only one left
            while await bench.rows(ended) != [(1,)]:
                await asyncio.sleep(0.02)
        began = "SELECT now() - state_change > interval '600ms' FROM pg_stat_activity"
        held = f"{began} WHERE datname = current_database() AND state = 'idle in transaction'"
        async with asyncio.timeout(15):
            while await bench.rows(held) != [(True,)]:
                await asyncio.sleep(0.02)
        with pytest.raises(Exception, match="could not obtain lock"):
            await second.execute(
                "SELECT 1 FROM sources WHERE id = %s FOR NO KEY UPDATE NOWAIT", (source["id"],)
            )
    finally:
        blocked.release()
    assert (await storing).status_code == 200
    assert bench.file(source).read_text() == "late"
    await second.close()
    await control.close()


async def test_a_removal_that_waited_for_a_hung_store_leaves_no_file(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request of the store is cancelled as well: its task, not the request, holds the lock."""
    source = await bench.ready("wiki", A)
    blocked = BlockedCall(monkeypatch, "rename")
    storing = asyncio.create_task(bench.send("PUT", path(source), body(source, "late")))
    await until(blocked.entered.is_set)
    storing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await storing
    removing = asyncio.create_task(bench.ok("DELETE", f"/{source['id']}"))
    await waits(bench)
    assert not removing.done()
    blocked.release()
    assert (await removing)["source"]["credentials_left"] is False
    assert bench.files() == []


async def waits(bench: Bench) -> None:
    query = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
    async with asyncio.timeout(15):
        while (await bench.rows(query))[0][0] == 0:
            await asyncio.sleep(0.01)


async def test_a_store_that_waited_for_a_removal_is_refused(bench: Bench) -> None:
    source = await bench.add("wiki", A)
    other = await bench.connection()
    async with other:
        async with other.transaction():
            await onboard_source.locked(other, UUID(source["id"]))
            storing = asyncio.create_task(bench.send("PUT", path(source), body(source)))
            await waits(bench)
            await remove(other, UUID(source["id"]))
        assert (await storing).json()["error"]["code"] == "removed"
    assert bench.files() == []


async def test_a_store_that_has_not_begun_ends_with_its_request(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot is taken by another source's store: the task is cancelled and frees its lock."""
    first, second = await bench.add("first", A), await bench.add("second", A)
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 0.3)
    short = bench.rebuilt(operator_timeout_seconds=1)
    real = console_reads.CredentialDirectory.read

    async def readable(directory: Any, ids: Any) -> Any:
        found = await real(directory, ids)
        return type(found)(True, {}) if ids == [UUID(second["id"])] else found

    blocked = BlockedCall(monkeypatch, "rename")
    try:
        assert (await short.send("PUT", path(first), body(first))).status_code == 503
        monkeypatch.setattr(console_reads.CredentialDirectory, "read", readable)
        monkeypatch.setattr(console_reads.CredentialDirectory, "look", nothing_stored)
        assert (await short.send("PUT", path(second), body(second))).status_code == 503
        await until(lambda: short.console.connections.active == 1)
        await short.edited(second, B)  # not locked
        assert len(blocked.threads) == 1
    finally:
        blocked.release()
    await until(lambda: short.console.connections.active == 0)
    assert bench.files() == [bench.file(first).name]


async def test_both_transactions_share_one_time_out(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", A)
    short = bench.rebuilt(operator_timeout_seconds=2)
    real = secret_bindings.get

    async def slow(*args: Any) -> Any:
        await asyncio.sleep(1.3)
        return await real(*args)

    monkeypatch.setattr(secret_bindings, "get", slow)  # once in each of the two
    response = await short.send("PUT", path(source), body(source, "new"))
    assert response.status_code == 503
    await until(lambda: short.console.connections.active == 0)
    assert bench.file(source).read_text() == VALUE


async def line_of(child: subprocess.Popen[str]) -> str:
    assert child.stdout is not None
    async with asyncio.timeout(30):
        return await asyncio.to_thread(child.stdout.readline)


async def test_a_hung_store_does_not_hold_the_shutdown(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic")
    await configure(aconn, source_id, {"token_ref": own(source_id)})
    changes = {key: str(value) for key, value in directories(tmp_path).items()}
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.operations.console_child"],
        cwd=REPOSITORY,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdin is not None
        given = {"url": db_url, "block": "rename", "timeout": 1, **changes}
        child.stdin.write(json.dumps(given) + "\n")
        child.stdin.flush()
        port, token = json.loads(await line_of(child))
        url = f"http://127.0.0.1:{port}{LIST}/{source_id}"
        async with httpx.AsyncClient(timeout=20, headers={"Authorization": f"Bearer {token}"}) as c:
            source = (await c.get(url)).json()["source"]
            storing = asyncio.create_task(c.put(f"{url}/credentials/token", json=body(source)))
            assert await line_of(child) == "blocked\n"
            child.send_signal(signal.SIGTERM)
            assert (await storing).status_code == 503
        code = await asyncio.to_thread(child.wait, 15)
        assert code in (0, -signal.SIGTERM)
    finally:
        child.kill()
        child.communicate()
