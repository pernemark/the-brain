"""A credential that is still being stored reaches no address it was not typed for (M12-62), also
when the store's database session, and with it the lock of the source's row, is gone. Real
PostgreSQL and a real directory; events, never a sleep, choose the moments. Every credential here
is made up."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import source_secrets
from brain.core.catalog.source_removal import remove
from brain.core.db import Database
from brain.core.log import JsonFormatter
from brain.core.secret_binding_policy import config_digest
from brain.operations import console_credentials, console_reads, onboard
from brain.operations.console_answer_calc import Directory
from brain.operations.console_reads import CredentialDirectory
from brain.operations.console_writes import StoreUnderWay
from brain.operations.onboard_definition import Definition
from brain.operations.operator_read import Budget, OperatorReads
from brain.testing import freezing_proxy as proxies
from brain.testing.freezing_proxy import FreezingProxy, freezing_proxy
from tests.api.read_support import CountingFactory, pool_settings
from tests.operations.console_support import ActiveConnections, Before, BlockedListing, own
from tests.operations.console_write_support import ENTERED, VALUE, Bench, BlockedCall, stated, until

pytestmark = pytest.mark.anyio
A = {**ENTERED, "url": "https://a.invalid"}
B = {**ENTERED, "url": "https://b.invalid"}
FOR_A = "synthetic-typed-for-a"
QUESTION = "b'SELECT 1'"  # as a wrapped connection sees the store's last question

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
    await onboard.update(bench.conn, source_id, given, bench.settings, [bench.type], person=True)
    digest = config_digest(bench.type, config)
    names = [own(source_id)]
    look = CredentialDirectory(bench.settings).look
    now = await onboard.show(bench.conn, source_id, bench.settings, look)
    await onboard.bind(
        bench.conn,
        source_id,
        names,
        expected_digest=digest,
        expected_state=now.source_state,
        look=look,
        settings=bench.settings,
        person=True,
    )


def credential(source: dict[str, Any]) -> str:
    return f"/{source['id']}/credentials/token"


def typed(source: dict[str, Any], value: str = FOR_A) -> dict[str, Any]:
    return {**stated(source), "value": value}


async def storing(bench: Bench, source: dict[str, Any], value: str = FOR_A) -> int:
    """The status of a store of ``value``."""
    return (await bench.send("PUT", credential(source), typed(source, value))).status_code


async def edit(bench: Bench, source: dict[str, Any]) -> int:
    return (await bench.send("PUT", f"/{source['id']}", bench.edit(source, B))).status_code


async def approval(bench: Bench, source: dict[str, Any]) -> int:
    body = {**stated(source), "references": ["console:token"]}
    return (await bench.send("POST", f"/{source['id']}/approve", body)).status_code


class Lapsing(Budget):
    """The time of a request that is used up when the test sets ``up``, not after some seconds, so
    that no other request needs a short time and none depends on the speed of the machine."""

    def __init__(self) -> None:
        super().__init__(None)
        self.up = asyncio.Event()

    @asynccontextmanager
    async def spend(self) -> AsyncIterator[None]:
        async with asyncio.timeout(None) as bound:

            async def watch() -> None:
                await self.up.wait()
                bound.reschedule(0)

            watching = asyncio.create_task(watch())
            try:
                yield
            finally:
                watching.cancel()


async def out_of_time(bench: Bench, source: dict[str, Any], held: Awaitable[None]) -> None:
    """A store whose request runs out of its time once ``held`` has come: the store is held."""
    budget = Lapsing()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OperatorReads, "budget", lambda _: budget)
        request = asyncio.create_task(storing(bench, source))
        await held
    budget.up.set()
    assert await request == 503


@contextmanager
def impatient() -> Iterator[None]:
    """For requests that find the directory hanging: they give up soon."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(console_reads, "directory_timeout_seconds", 0.1)
        yield


def why_unavailable(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The class name behind each fixed 503 so far; then forgets the records."""
    name = "brain.operations.access"
    found = [each.__dict__["fields"]["error"] for each in caplog.records if each.name == name]
    caplog.clear()
    return found


REFUSED = StoreUnderWay.__name__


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
    bench: Bench, base: Path
) -> AsyncIterator[tuple[FreezingProxy, CountingFactory, Bench]]:
    """The app with the pool it has in production, of one connection, behind a proxy."""
    base.mkdir()
    async with freezing_proxy(bench.url) as (proxy, proxied):
        database = Database(pool_settings(proxied, base))
        await database.open()
        try:
            factory = CountingFactory(database.connection)
            yield proxy, factory, bench.rebuilt(connections=factory)
        finally:
            proxy.thaw()
            await database.close()


async def test_a_store_on_a_frozen_path_puts_nothing_in_place(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The console does not learn that the session has ended until the path is back. Then the pool
    of one has its connection again (M12-64), and the same app edits and stores."""
    source = await bench.ready("wiki", A)
    async with behind_a_proxy(bench, tmp_path / "pool") as (proxy, factory, used):
        blocked = BlockedCall(monkeypatch, "fsync")
        try:
            await out_of_time(used, source, until(blocked.entered.is_set))
            proxy.freeze()
            await end_session(bench)
            await by_the_command(bench, source)
        finally:
            blocked.release()
        assert factory.open == 1  # the kept task still waits
        proxy.thaw()  # the server's close is passed on
        await until(lambda: factory.open == 0)
        assert bench.files() == [bench.file(source).name]
        assert bench.file(source).read_text() == VALUE
        changed = await bench.detail(source)
        assert await edit(used, changed) == 200
        assert await storing(used, await used.detail(changed), "synthetic-later") == 200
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
    app = bench.rebuilt()
    blocked = BlockedCall(monkeypatch, "rename")
    try:
        await out_of_time(app, source, until(blocked.entered.is_set))
        await end_session(bench)
        before = await bench.everything()
        with caplog.at_level(logging.INFO, "brain.operations"):
            assert await edit(app, source) == 503
            assert await approval(app, source) == 503
        assert await bench.everything() == before
        assert not [each for each in caplog.records if each.name == "brain.operations.onboard"]
        assert why_unavailable(caplog)[-2:] == [REFUSED] * 2  # and no time-out
        # Everything else goes on: the reads, a sync, and the emergency stop.
        with impatient():
            assert (await app.detail(source))["state"] == "on"
            assert (await app.send("GET", "")).status_code == 200
            assert (await app.send("POST", f"/{source['id']}/sync", {})).status_code == 202
            assert (await app.post(source, "disable"))["source"]["state"] != "on"
        if ending == "not renamed":
            blocked.fail()
    finally:
        blocked.release()
    await idle(app)
    late = FOR_A if ending == "renamed" else VALUE
    assert bench.file(source).read_text() == late
    assert bench.files() == [bench.file(source).name]
    source = await app.approve(await app.detail(source))
    assert await edit(app, source) == 200
    changed = await app.detail(source)
    await app.approve(await app.store(changed, "synthetic-typed-for-b"))
    assert await bench.job_reads(source) == "synthetic-typed-for-b"


async def test_a_source_is_removed_while_its_store_hangs_in_the_rename(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", A)
    app = bench.rebuilt()
    blocked = BlockedCall(monkeypatch, "rename")
    try:
        await out_of_time(app, source, until(blocked.entered.is_set))
        await end_session(bench)
        with impatient():
            removed = (await app.ok("DELETE", f"/{source['id']}"))["source"]
        assert (removed["state"], removed["credentials_left"]) == ("removed", True)
    finally:
        blocked.release()
    await idle(app)
    assert (await app.ok("DELETE", f"/{source['id']}"))["source"]["credentials_left"] is False
    assert bench.files() == []


# --- criterion 3: the race ------------------------------------------------------------------------


class Watched(ActiveConnections):
    """``wrap`` for the numbered connections only, and a store's connection can be kept back after
    its commit: ``late`` is the number of the connection, ``back`` lets it go."""

    def __init__(self, url: str, wraps: dict[int, Any] | None = None, late: int = 0) -> None:
        super().__init__(url)
        self._wraps = wraps or {}
        self._late = late
        self.back = asyncio.Event()

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        async with super()._connect() as conn:
            number = self.borrows
            wrap = self._wraps.get(number)
            yield conn if wrap is None else wrap(conn)
            if number == self._late:
                await self.back.wait()


async def waits_for_the_lock(bench: Bench) -> None:
    query = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
    async with asyncio.timeout(15):
        while (await bench.rows(f"{query} AND datname = current_database()"))[0][0] == 0:
            await asyncio.sleep(0.01)


def readable_for(
    monkeypatch: pytest.MonkeyPatch, bench: Bench, source: dict[str, Any], gate: Any = None
) -> None:
    """The directory is found readable for ``source`` although its one thread is busy, as when it
    hangs just after. ``gate`` is awaited before the look that no lock is held for."""
    real = console_reads.CredentialDirectory.read

    async def read(directory: Any, ids: Any) -> Any:
        if ids != [UUID(source["id"])]:
            return await real(directory, ids)
        if gate is not None:
            await gate()
        return on_disk(bench, source)

    monkeypatch.setattr(console_reads.CredentialDirectory, "read", read)
    seen_under_the_lock(monkeypatch, bench, source)


def on_disk(bench: Bench, source: dict[str, Any]) -> Directory:
    path = bench.file(source)
    times = {"token": path.stat().st_mtime_ns} if path.exists() else {}
    return Directory(True, {UUID(source["id"]): source_secrets.Held(times, bool(times))})


def seen_under_the_lock(
    monkeypatch: pytest.MonkeyPatch, bench: Bench, source: dict[str, Any]
) -> None:
    """What is stored for ``source`` is found while its row is locked, whatever the thread does."""
    real = console_reads.CredentialDirectory.look

    async def look(directory: Any, source_id: UUID) -> Directory:
        if source_id != UUID(source["id"]):
            return await real(directory, source_id)
        return on_disk(bench, source)

    monkeypatch.setattr(console_reads.CredentialDirectory, "look", look)


async def test_a_store_made_after_the_look_of_an_edit_finds_other_settings(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", A)
    looked, go, asked, made = (asyncio.Event() for _ in range(4))

    async def hold() -> None:
        looked.set()
        await go.wait()

    async def between_the_steps() -> None:
        asked.set()
        await made.wait()

    readable_for(monkeypatch, bench, source, between_the_steps)
    # The first connection is the store's first transaction, the second the edit's.
    held = Watched(bench.url, {2: lambda conn: Before(conn, "INSERT INTO sources", hold)})
    app = bench.rebuilt(connections=held)
    request = asyncio.create_task(storing(app, source))
    await asked.wait()
    editing = asyncio.create_task(edit(app, source))
    await looked.wait()
    made.set()
    await waits_for_the_lock(bench)
    go.set()
    assert await editing == 200
    assert await request == 409
    assert (await bench.detail(source))["settings"] == B
    assert bench.files() == []


@pytest.mark.parametrize("change", [edit, approval])
async def test_a_change_that_waited_for_the_lock_of_a_lost_session_is_refused(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, change: Any
) -> None:
    source = await bench.ready("wiki", A)
    blocked = BlockedCall(monkeypatch, "rename")
    request = asyncio.create_task(storing(bench, source))
    try:
        await until(blocked.entered.is_set)
        changing = asyncio.create_task(change(bench, source))
        await waits_for_the_lock(bench)
        await end_session(bench)
        assert await changing == 503
        assert why_unavailable(caplog) == [REFUSED]
    finally:
        blocked.release()
    assert await request == 503
    # The file came into place, which nobody was told.
    assert await change(bench, source) == 409
    assert await change(bench, await bench.detail(source)) == 200


@pytest.mark.parametrize("change", [edit, approval])
async def test_a_change_that_waited_for_an_ordinary_store_goes_on(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, change: Any
) -> None:
    """Also between the store's commit and the end of its task, where the test holds it. It is not
    refused for the store, but `changed`: another credential is stored than the one it knew."""
    source = await bench.ready("wiki", A)
    late = Watched(bench.url, late=2)
    app = bench.rebuilt(connections=late)
    blocked = BlockedCall(monkeypatch, "rename")
    request = asyncio.create_task(storing(app, source))
    try:
        await until(blocked.entered.is_set)
        changing = asyncio.create_task(change(app, source))
        await waits_for_the_lock(bench)
        blocked.release()
        assert await changing == 409
        assert await change(app, await bench.detail(source)) == 200
        assert not request.done()
    finally:
        blocked.release()
        late.back.set()
    assert await request == 200
    assert bench.file(source).read_text() == FOR_A


async def test_an_edit_is_refused_while_a_store_waits_for_the_one_thread(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source, other = await bench.add("wiki", A), await bench.add("other", A)
    readable_for(monkeypatch, bench, source)
    listing = BlockedListing(monkeypatch)
    try:
        with impatient():
            await bench.detail(other)  # its listing hangs, and holds the thread
        assert listing.entered.is_set()
        request = asyncio.create_task(storing(bench, source))
        await until_in_transaction(bench)
        await end_session(bench)
        assert await edit(bench, source) == 503
        assert why_unavailable(caplog) == [REFUSED]
    finally:
        listing.release()
    assert await request == 409
    assert bench.files() == []
    assert await edit(bench, source) == 200


async def until_in_transaction(bench: Bench) -> None:
    """Until a store waits for the directory, with its transaction open and ``_KEEP_OPEN`` set."""
    query = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND state = 'idle in transaction' AND query LIKE 'SET LOCAL idle_in%%'"
    )
    async with asyncio.timeout(15):
        while (await bench.rows(query))[0][0] == 0:
            await asyncio.sleep(0.01)


# --- criterion 4: no leftover ---------------------------------------------------------------------

ENDINGS = ("refused", "not written", "not renamed", "not begun", "out of time", "cancelled")


@pytest.mark.parametrize("ending", ENDINGS)
async def test_after_a_store_that_did_not_end_well_the_source_can_be_changed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    source, other = await bench.add("wiki", A), await bench.add("other", A)
    app = bench.rebuilt()
    if ending == "refused":
        assert await storing(app, source, " ") == 422
    elif ending in ("not written", "not renamed"):
        call = BlockedCall(monkeypatch, "fsync" if ending == "not written" else "rename")
        call.fail()
        call.release()
        assert await storing(app, source) == 409
    elif ending == "not begun":
        readable_for(monkeypatch, bench, source)
        listing = BlockedListing(monkeypatch)
        try:
            with impatient():
                await app.detail(other)
                await out_of_time(app, source, until_in_transaction(bench))
                await idle(app)
                assert await edit(app, source) == 200  # with the thread still busy
        finally:
            listing.release()
        source = await bench.detail(source)
    else:
        blocked = BlockedCall(monkeypatch, "fsync")
        try:
            if ending == "cancelled":
                request = asyncio.create_task(storing(app, source))
                await until(blocked.entered.is_set)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
            else:
                await out_of_time(app, source, until(blocked.entered.is_set))
        finally:
            blocked.release()
    await idle(app)
    left = [bench.file(source).name] if ending in ("out of time", "cancelled") else []
    assert bench.files() == left  # and no temporary file
    source = await app.approve(await app.detail(source))
    assert await edit(app, source) == 200


async def test_an_edit_is_refused_until_the_temporary_file_is_removed_too(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = await bench.add("wiki", A)
    writing, removing = BlockedCall(monkeypatch, "fsync"), BlockedCall(monkeypatch, "unlink")
    request = asyncio.create_task(storing(bench, source))
    try:
        await until(writing.entered.is_set)
        await end_session(bench)
        writing.release()
        await until(removing.entered.is_set)
        assert await edit(bench, source) == 503
        assert why_unavailable(caplog) == [REFUSED]
    finally:
        writing.release()
        removing.release()
    assert await request == 409
    assert bench.files() == []
    assert await edit(bench, source) == 200


class LastMoment(Lapsing):
    """Gives the slot of the one thread back in the turn in which the request gives up."""

    def __init__(self) -> None:
        super().__init__()
        self.slot: asyncio.Semaphore | None = None

    @asynccontextmanager
    async def spend(self) -> AsyncIterator[None]:
        async with super().spend():
            try:
                yield
            finally:
                if self.slot is not None and self.up.is_set():
                    self.slot.release()


async def test_no_thread_starts_once_the_request_has_given_up(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", A)
    budget = LastMoment()
    waits = asyncio.Event()
    started: list[str] = []
    real, store = CredentialDirectory.write, source_secrets.store

    async def write(directory: Any, *args: Any) -> Any:
        budget.slot = directory._thread._slot
        await budget.slot.acquire()  # another store's thread, so to say
        waits.set()
        return await real(directory, *args)

    def noted(*args: Any) -> Any:
        started.append("a thread")
        return store(*args)

    monkeypatch.setattr(source_secrets, "store", noted)
    with monkeypatch.context() as patched:
        patched.setattr(CredentialDirectory, "write", write)
        patched.setattr(OperatorReads, "budget", lambda _: budget)
        request = asyncio.create_task(storing(bench, source))
        await waits.wait()
        await asyncio.sleep(0)
        budget.up.set()
        assert await request == 503
    await idle(bench)
    assert (started, bench.files()) == ([], [])
    assert budget.slot is not None
    assert not budget.slot.locked()
    assert await edit(bench, source) == 200  # no store is under way
    assert await storing(bench, await bench.detail(source)) == 200
    assert started == ["a thread"]


async def test_a_store_that_never_got_its_transaction_is_forgotten(bench: Bench) -> None:
    source = await bench.add("wiki", A)

    def lost(_: Any) -> Any:
        raise OSError("synthetic")

    app = bench.rebuilt(connections=Watched(bench.url, {2: lost}))
    assert await storing(app, source) == 503
    assert await edit(app, source) == 200
    assert bench.files() == []


async def test_a_removal_between_the_two_steps_takes_the_temporary_file(bench: Bench) -> None:
    source = await bench.ready("wiki", A)
    seen: list[str] = []

    async def removal() -> None:
        seen.extend(name for name in bench.files() if name.startswith("."))
        await end_session(bench)
        removed = (await app.ok("DELETE", f"/{source['id']}"))["source"]
        assert removed["credentials_left"] is False
        assert bench.files() == []

    held = Watched(bench.url, {2: lambda conn: Before(conn, QUESTION, removal)})
    app = bench.rebuilt(connections=held)
    assert await storing(app, source) == 409
    assert len(seen) == 1
    assert bench.files() == []


async def test_with_two_stores_of_a_source_both_must_have_ended(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = await bench.ready("wiki", A)
    app = bench.rebuilt(connections=ActiveConnections(bench.url))
    readable_for(monkeypatch, bench, source)
    renaming, writing = BlockedCall(monkeypatch, "rename"), None
    first = asyncio.create_task(storing(app, source))
    try:
        await until(renaming.entered.is_set)
        await end_session(bench)
        writing = BlockedCall(monkeypatch, "fchmod")
        second = asyncio.create_task(storing(app, source, "synthetic-second"))
        await until_in_transaction(bench)
        await end_session(bench)
        renaming.release()
        await until(writing.entered.is_set)
        await until(lambda: app.console.connections.active == 1)  # the first is over
        assert bench.file(source).read_text() == FOR_A
        assert await edit(app, source) == 503
        assert why_unavailable(caplog)[-1] == REFUSED
    finally:
        renaming.release()
        if writing is not None:
            writing.release()
    assert (await first, await second) == (503, 409)
    assert bench.file(source).read_text() == FOR_A
    assert bench.files() == [bench.file(source).name]
    assert await edit(app, source) == 409  # the first value is there
    assert await edit(app, await bench.detail(source)) == 200


# --- the question, and how old its answer may be --------------------------------------------------


def questions(conn: Any, seen: list[str]) -> Any:
    """``conn``, which notes each question in ``seen``."""

    class Noted(Before):
        async def execute(self, query: Any, params: Any = None) -> Any:
            if QUESTION in str(query):
                seen.append("question")
            return await super().execute(query, params)

    return Noted(conn, "nothing", None)  # type: ignore[arg-type]


async def test_the_session_is_asked_before_the_rename(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", A)
    seen: list[str] = []
    real = os.rename

    def rename(*args: Any, **kwargs: Any) -> None:
        seen.append("rename")
        real(*args, **kwargs)

    monkeypatch.setattr(os, "rename", rename)
    app = bench.rebuilt(connections=Watched(bench.url, {2: lambda conn: questions(conn, seen)}))
    assert await storing(app, source) == 200
    assert set(seen[:-1]) == {"question"}  # more than one on a machine that is very slow
    assert seen[-1] == "rename"


@pytest.mark.parametrize("lost", [True, False], ids=["the session ends", "it lives"])
async def test_an_answer_that_got_old_behind_another_source_is_asked_for_again(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    """The listing of another source holds the one thread when the rename wants it."""
    source, other = await bench.ready("wiki", A), await bench.add("other", A)
    seen: list[str] = []
    listings: list[BlockedListing] = []

    seen_under_the_lock(monkeypatch, bench, source)

    async def hang() -> None:
        listings.append(BlockedListing(monkeypatch))
        with impatient():
            await app.detail(other)

    held = Watched(bench.url, {2: lambda conn: Before(questions(conn, seen), QUESTION, hang)})
    app = bench.rebuilt(connections=held)
    request = asyncio.create_task(storing(app, source))
    try:
        await until(lambda: listings and held.active == 1 and seen)
        await asyncio.sleep(console_credentials.ANSWER_SECONDS + 0.2)
        if lost:
            await end_session(bench)
            await by_the_command(bench, source)
    finally:
        await until(lambda: listings)
        listings[0].release()
    assert await request == (409 if lost else 200)
    assert len(seen) >= 2
    assert bench.file(source).read_text() == (VALUE if lost else FOR_A)
    assert bench.files() == [bench.file(source).name]


class HeldAnswers(FreezingProxy):
    """Also cut in one direction only: what the server sends, a close included, is held until
    ``answers`` is set, and what the client sends goes through."""

    def __init__(self, host: str, port: int) -> None:
        super().__init__(host, port)
        self.answers = asyncio.Event()
        self.answers.set()

    async def _pump(self, reader: Any, writer: Any, from_client: bool) -> None:
        gated: Any = reader if from_client else _Gated(reader, self)
        await super()._pump(gated, writer, from_client)


class _Gated:
    """The server's side of the connection, read by the proxy."""

    def __init__(self, inner: asyncio.StreamReader, proxy: HeldAnswers) -> None:
        self._inner, self._proxy = inner, proxy

    async def read(self, size: int) -> bytes:
        data = await self._inner.read(size)
        await self._proxy.answers.wait()
        return data


async def test_an_answer_that_was_held_up_on_its_way_is_an_old_one(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The server has the question and answers it, and only then its session ends. The console
    gets that answer after the source was changed and bound: its age counts from the question."""
    monkeypatch.setattr(proxies, "FreezingProxy", HeldAnswers)
    source = await bench.ready("wiki", A)
    async with behind_a_proxy(bench, tmp_path / "pool") as (proxy, factory, used):
        assert isinstance(proxy, HeldAnswers)
        blocked = BlockedCall(monkeypatch, "fsync")
        try:
            await out_of_time(used, source, until(blocked.entered.is_set))
            proxy.answers.clear()
            blocked.release()
            await until_answered(bench)
            await end_session(bench)
            await by_the_command(bench, source)
            await asyncio.sleep(console_credentials.ANSWER_SECONDS + 0.2)
        finally:
            blocked.release()
            proxy.answers.set()
        await until(lambda: factory.open == 0)
        assert await bench.job_reads(source) == VALUE
        assert bench.files() == [bench.file(source).name]


async def until_answered(bench: Bench) -> None:
    """Until the server has answered the question of the store."""
    query = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND state = 'idle in transaction' AND query = 'SELECT 1'"
    )
    async with asyncio.timeout(15):
        while (await bench.rows(query))[0][0] == 0:
            await asyncio.sleep(0.01)


async def test_after_three_answers_that_got_too_old_the_store_has_failed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", A)
    seen: list[str] = []
    monkeypatch.setattr(console_credentials, "ANSWER_SECONDS", -1.0)
    app = bench.rebuilt(connections=Watched(bench.url, {2: lambda conn: questions(conn, seen)}))
    assert await storing(app, source) == 409
    assert seen == ["question"] * 3
    assert bench.files() == [bench.file(source).name]
    assert bench.file(source).read_text() == VALUE
    assert await edit(app, source) == 200


# --- the pool of the process (M12-64), and the records (criterion 5) ------------------------------


@pytest.mark.parametrize("begun", [True, False], ids=["begun", "not begun"])
async def test_a_store_whose_request_was_cancelled_gives_its_connection_back(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, begun: bool
) -> None:
    """Once the thread has started the kept task goes on and commits, whatever happens to its
    request; before that it is cancelled. A pool of one serves the next request either way."""
    source, other = await bench.add("wiki", A), await bench.add("other", A)
    async with behind_a_proxy(bench, tmp_path / "pool") as (_, factory, used):
        held: BlockedCall | BlockedListing
        if begun:
            held = BlockedCall(monkeypatch, "rename")
        else:
            readable_for(monkeypatch, bench, source)
            held = BlockedListing(monkeypatch)
            with impatient():
                await used.detail(other)
        request = asyncio.create_task(storing(used, source))
        try:
            await (until(held.entered.is_set) if begun else until_in_transaction(bench))
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            if not begun:
                await until(lambda: factory.open == 0)
        finally:
            held.release()
        await until(lambda: factory.open == 0)
        assert bench.files() == ([bench.file(source).name] if begun else [])
        assert await edit(used, await used.detail(source)) == 200


async def test_the_records_of_a_store_that_lost_its_session_name_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The temporary file cannot be removed either: one record says so, and a removal takes it."""
    source = await bench.add("wiki", A)
    blocked, unlink = BlockedCall(monkeypatch, "fsync"), BlockedCall(monkeypatch, "unlink")
    unlink.fail()
    unlink.release()
    with caplog.at_level(logging.DEBUG):
        request = asyncio.create_task(bench.send("PUT", credential(source), typed(source)))
        await until(blocked.entered.is_set)
        await end_session(bench)
        await by_the_command(bench, source)
        blocked.release()
        response = await request
    assert response.json()["error"]["code"] == "credential_entry_off"
    said = [JsonFormatter().format(r) + repr(vars(r)) for r in caplog.records]
    ours = [text for text in said if "HTTP Request" not in text]  # the tests' own client
    assert sum("temporary credential file not removed" in text for text in ours) == 1
    secret = (FOR_A, own(UUID(source["id"])), "console:token", "a.invalid", "b.invalid")
    for text in [*ours, response.text]:
        assert not [each for each in (*secret, str(bench.entered)) if each in text]
    (left,) = bench.files()
    assert left.startswith(".")
    monkeypatch.undo()
    assert (await bench.ok("DELETE", f"/{source['id']}"))["source"]["credentials_left"] is False
    assert bench.files() == []
