"""The console carries out what a client asked for (``docs/work/M13-29.md`` criteria 4 to 8): what
is compared before a connector is built, the one place for a test, and how it stops. Real
PostgreSQL and a real directory for credentials. Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest

from brain.core import secret_ahead
from brain.core.connector_api import ConnectorError
from brain.operations import dry_run as dry_run_module
from brain.operations import request_steps
from brain.operations.operator_access import MCP_NAME
from brain.operations.request_steps import RequestSteps
from brain.operations.test_place import Place
from tests.core.operator_request_support import ENABLE, TEST, put, update
from tests.core.secret_hang_support import Held as HeldThreads
from tests.operations.console_write_support import shown_for_a_test
from tests.operations.request_tool_support import Bench, Gate, Json, Rig, requests, until
from tests.operations.support import OPERATOR, operator
from tests.operations.test_console_unreadable import FORM, spoil
from tests.operations.unconfirmed_support import Held, at_the_load, marked
from tests.operations.unconfirmed_support import insert as insert_source

pytestmark = pytest.mark.anyio

OLD = {"base_url": "https://old.example.org"}
NEW = {"base_url": "https://new.example.org"}
ENTERED = {"credential_ref": "console:token", **OLD}
NOT_STARTED = [("not_started", None)]


def about(source: Json, **columns: Any) -> Json:
    """The columns of a row about this source as it was read."""
    return {
        **{"source_id": UUID(source["id"]), "settings_digest": source["settings_digest"]},
        **{"steps": [TEST], "needs_person": False, **columns},
    }


async def confirmed(bench: Bench, source: Json, *steps: Json, by: str = OPERATOR) -> int:
    """A request that a person confirmed, in the queue."""
    number = await put(
        bench.conn, "waiting", **about(source, needs_person=True, steps=list(steps or [TEST]))
    )
    decided = "state = 'queued', decided_by = %s, decided_at = now()"
    await update(bench.conn, number, decided, by)
    return number


async def asked_before(bench: Bench, source: Json) -> int:
    """A request in the queue that no process has seen yet."""
    async with requests(bench, performs=False) as rig:
        return await rig.ask(source)


# --- criterion 4: the step compares again ---------------------------------------------------------


async def by_a_person(bench: Bench, source: Json) -> None:
    await bench.edited(source, NEW)


async def the_schedule(bench: Bench, source: Json) -> None:
    async with requests(bench, performs=False) as rig:
        body = bench.edit_by_a_client(source, OLD, schedule="0 * * * *")
        await rig.both.ok("edit_source", source=source["id"], **body)


async def removed(bench: Bench, source: Json) -> None:
    await bench.ok("DELETE", f"/{source['id']}")


CHANGES: dict[str, tuple[Callable[[Bench, Json], Awaitable[None]], str]] = {
    "a person changes the settings": (by_a_person, "changed"),
    "a client changes the schedule": (the_schedule, "changed"),
    "removed": (removed, "removed"),
}


@pytest.mark.parametrize("name", CHANGES)
async def test_what_changed_since_it_was_asked_for(bench: Bench, name: str) -> None:
    change, code = CHANGES[name]
    source = await bench.add("wiki", OLD)
    number = await asked_before(bench, source)
    await change(bench, source)
    async with requests(bench) as rig:
        state, failed, ((outcome, step),) = await rig.outcome(number)
        assert (state, failed) == ("failed", code)
        # Its removal is seen before the step begins, the digest by the test itself.
        wanted = ("not_started", None) if name == "removed" else ("failed", "changed")
        assert (outcome, step) == wanted
        assert (await rig.get(number))["steps"] == [TEST]
    assert bench.connector.sources == []


@pytest.mark.parametrize("name", CHANGES)
async def test_what_changed_directly_before_the_row_is_read(
    bench: Bench, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    change, code = CHANGES[name]
    source = await bench.add("wiki", OLD)
    number = await asked_before(bench, source)
    at_the_load(monkeypatch, lambda: change(bench, source))
    async with requests(bench) as rig:
        assert await rig.outcome(number) == ("failed", code, [("failed", code)])
    assert bench.connector.sources == []


async def test_a_change_after_the_row_was_read_is_not_tested(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connector has the address of the digest that was asked for: the row is read once."""
    source = await bench.add("wiki", OLD)
    held = Held(monkeypatch, dry_run_module, "load")
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await until(lambda: held.reached)
        await bench.edited(source, NEW)
        held.release()
        assert await rig.outcome(number) == ("done", None, [("done", None)])
    (used,) = bench.connector.sources
    assert used.config == OLD


async def test_a_change_while_the_credential_is_read_is_seen(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.ready("wiki", ENTERED)
    held = HeldThreads().reads(monkeypatch, "read_source_secret_file")
    try:
        async with requests(bench) as rig:
            number = await rig.ask(source)
            await held.arrived()
            await bench.edited(source, {**ENTERED, **NEW})
            held.release()
            assert await rig.outcome(number) == ("failed", "changed", [("failed", "changed")])
    finally:
        held.release()
    assert bench.connector.sources == []


@FORM
@pytest.mark.parametrize("gone", [False, True])
async def test_settings_that_became_unreadable(bench: Bench, form: str, gone: bool) -> None:
    source = await bench.add("wiki", {})
    number = await asked_before(bench, source)
    if gone:
        await removed(bench, source)
    await spoil(bench, source, form)
    async with requests(bench) as rig:
        code = "removed" if gone else "changed"
        assert await rig.outcome(number) == ("failed", code, NOT_STARTED)
    assert bench.connector.sources == []


async def test_a_database_that_is_away_is_no_change(bench: Bench) -> None:
    """Nobody knows whether the step's transaction was committed, so the step is ``unknown``."""
    source = await bench.add("wiki", {})
    number = await asked_before(bench, source)
    with pytest.MonkeyPatch.context() as patched:

        async def away(*_: object) -> Any:
            raise OSError("canary")

        patched.setattr(request_steps, "locked_source", away)
        async with requests(bench) as rig:
            wanted = ("failed", "unavailable", [("unknown", "unavailable")])
            assert await rig.outcome(number) == wanted
    assert bench.connector.sources == []


async def test_a_directory_that_cannot_be_read_is_no_test(bench: Bench) -> None:
    source = await bench.ready("wiki", ENTERED)
    away = bench.rebuilt(source_secrets_dir=bench.entered / "absent")
    async with requests(away) as rig:
        code = "credential_entry_off"
        assert await rig.outcome(await rig.ask(source)) == ("failed", code, [("failed", code)])
    assert bench.connector.sources == []


# --- criterion 5: expiry --------------------------------------------------------------------------


async def test_what_waited_24_hours_is_not_carried_out(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    old = await put(bench.conn, "too old", **about(source))
    async with requests(bench) as rig:
        await rig.idle()
        assert (await rig.stored(old))["state"] == "queued"  # nobody took it
        found = await rig.get(old)
        assert (found["state"], found["result"]) == ("expired", None)
        assert (await rig.ok("list_requests", state="expired"))["requests"][0]["number"] == old
        assert await rig.outcome(await rig.ask(source)) == ("done", None, [("done", None)])
    assert len(bench.connector.sources) == 1


# --- criterion 6: the lease, and the end ----------------------------------------------------------


async def test_a_lease_that_ended_ends_the_test(bench: Bench) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        await rig.update(number, "lease_until = now() - interval '1 second'")
        assert (await rig.get(number))["state"] == "lost"
        await rig.minute()
        rig.time.go_on(60)
        await until(lambda: gate.cancelled == 1)
        assert await rig.outcome(number) == ("failed", "stopped", [("unknown", "stopped")])
        assert await rig.place.for_request(nothing) is None  # the place is free
    assert (len(bench.connector.sources), gate.cancelled) == (1, 1)


async def nothing() -> None:
    return None


async def test_a_process_that_hung_does_not_begin(bench: Bench) -> None:
    """The lease ended while the request waited for the place: its step's transaction sees it."""
    source, other, gate = await bench.add("wiki", {}), await bench.add("other", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await gate.reached()
        number = await rig.ask(source)
        await rig.time.asleep(300)  # it waits for the place
        await rig.update(number, "lease_until = now() - interval '1 second'")
        gate.go.set()
        await page
        await rig.idle()
        assert await rig.outcome(number) == ("failed", "stopped", NOT_STARTED)
    assert [str(each.id) for each in bench.connector.sources] == [other["id"]]


async def test_a_console_that_ends_stops_the_test(bench: Bench) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        waits = await rig.ask(await bench.add("other", {}))
    assert gate.cancelled == 1
    assert rig.server.connections.active == 0
    stored = await rig.stored(number)
    assert (stored["state"], stored["failed_code"]) == ("failed", "stopped")
    assert stored["result"]["steps"][0]["outcome"] == "unknown"
    assert (await rig.stored(waits))["state"] == "queued"
    bench.connector.hook = None
    async with requests(bench) as after:  # the next process has the rest
        assert (await after.outcome(waits))[0] == "done"
        assert (await after.outcome(number))[1] == "stopped"


async def away(bench: Bench, table: str = "operator_requests") -> Callable[[], Awaitable[None]]:
    """Every statement on ``table`` fails, until what this gives is called."""
    await bench.conn.execute(f"ALTER TABLE {table} RENAME TO away".encode())

    async def back() -> None:
        await bench.conn.execute(f"ALTER TABLE away RENAME TO {table}".encode())

    return back


async def test_an_end_that_cannot_be_written_at_first(bench: Bench) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        back = await away(bench)
        gate.go.set()
        await rig.time.asleep(5)
        await back()
        assert (await rig.stored(number))["state"] == "running"
        rig.time.go_on(5)
        assert await rig.outcome(number) == ("done", None, [("done", None)])


async def test_an_end_that_is_never_written_is_lost(bench: Bench) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        back = await away(bench)
        gate.go.set()
        await rig.time.asleep(5)
        rig.time.go_on(296)
        await rig.idle()
        await back()
        assert (await rig.stored(number))["state"] == "running"
        await rig.update(number, "lease_until = now() - interval '1 second'")
        found = await rig.get(number)
        assert (found["state"], found["result"], found["failed_code"]) == ("lost", None, None)
        # Nobody takes it again, and the source can be tested anew.
        rig.time.go_on(30)
        await rig.idle()
        assert (await rig.stored(number))["state"] == "running"
        assert (await rig.outcome(await rig.ask(source)))[0] == "done"
    assert len(bench.connector.sources) == 2


# --- criterion 7: the one place -------------------------------------------------------------------


@asynccontextmanager
async def counted(bench: Bench) -> AsyncIterator[list[int]]:
    """How many connectors were at work, each time that one began or ended."""
    seen, real = [0], bench.connector.discover

    async def discover(source: Any) -> Any:
        seen.append(seen[-1] + 1)
        try:
            return await real(source)
        finally:
            seen.append(seen[-1] - 1)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(bench.connector, "discover", discover)
        yield seen


async def test_a_test_gives_way_to_a_person(bench: Bench) -> None:
    source, other = await bench.add("wiki", {}), await bench.add("other", {})
    first, second = Gate(over=asyncio.Event()), Gate()

    async def hook(used: Any) -> None:
        await (first if str(used.id) == source["id"] else second)(used)

    bench.connector.hook = hook
    async with counted(bench) as at_work, requests(bench) as rig:
        number = await rig.ask(source)
        await first.reached()
        assert rig.server.connections.active == 0  # nothing is borrowed while a connector works
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await until(lambda: first.cancelled == 1)
        for _ in range(20):  # as many turns as the person's test would need to be at work
            await rig.bench.detail(other)
        assert not second.entered.is_set()
        assert first.over is not None
        first.over.set()
        await second.reached()
        wanted = ("failed", "gave_way", [("failed", "gave_way")])
        assert await rig.outcome(number) == wanted
        # The next one waits for the person's.
        again = await rig.ask(source)
        await rig.time.asleep(300)
        assert (await rig.get(again))["state"] == "running"
        assert rig.server.connections.active == 0
        first.go.set()
        second.go.set()
        assert (await page)["report"]["passed"] is True
        assert (await rig.outcome(again))[0] == "done"
    assert second.cancelled == 0
    assert max(at_work) == 1
    assert at_work[-1] == 0


async def _raises_its_own() -> None:
    raise ConnectorError("canary")


async def _breaks() -> None:
    raise RuntimeError("canary")


async def _goes_on() -> None:
    """The connector takes no notice, so its report passes."""


@pytest.mark.parametrize("makes", [_raises_its_own, _breaks, _goes_on])
async def test_a_test_that_gave_way_says_so_whatever_its_connector_makes_of_it(
    bench: Bench, makes: Callable[[], Awaitable[None]]
) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.backend.add("item", "docs/item.txt", b"text", principals=[f"{bench.type}:group/g"])

    async def hook(used: Any) -> None:
        try:
            await gate(used)
        except asyncio.CancelledError:
            await makes()

    bench.connector.hook = hook
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        page = asyncio.create_task(rig.bench.post(await rig.bench.detail(source), "test"))
        await until(lambda: gate.cancelled == 1)
        gate.go.set()
        assert (await page)["report"]["passed"] is True
        assert await rig.outcome(number) == ("failed", "gave_way", [("failed", "gave_way")])


@pytest.mark.parametrize("how", ["the process ends", "nobody may act"])
async def test_a_step_that_waits_for_the_place_has_not_begun(bench: Bench, how: str) -> None:
    """Mutation: ``at_work`` set before the wait."""
    source, other, gate = await bench.add("wiki", {}), await bench.add("other", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await gate.reached()
        number = await rig.ask(source)
        await rig.time.asleep(300)  # it waits for the place
        await rig.minute()
        if how == "the process ends":
            code = "stopped"
            await rig.performer.ended()
        else:
            code = "not_allowed"
            await operator(bench.conn, MCP_NAME, enabled=False)
            rig.time.go_on(60)
        assert await console_outcome(rig, number) == ("failed", code, NOT_STARTED)
        gate.go.set()
        await page
    assert [str(each.id) for each in bench.connector.sources] == [other["id"]]


async def test_an_error_before_a_step_begins(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The class of the error is in the log alone: no step has a report."""
    source = await bench.add("wiki", {})

    async def broken(*_: object) -> Any:
        raise LookupError("canary")

    monkeypatch.setattr(Place, "for_request", broken)
    async with requests(bench) as rig:
        number = await rig.ask(source)
        assert await rig.outcome(number) == ("failed", "error", NOT_STARTED)
        assert (await rig.get(number))["result"]["steps"][0]["report"] is None
    assert "LookupError" in str([getattr(r, "fields", None) for r in caplog.records])


async def test_a_request_does_not_wait_for_ever(bench: Bench) -> None:
    source, other, gate = await bench.add("wiki", {}), await bench.add("other", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await gate.reached()
        number = await rig.ask(source)
        await rig.time.asleep(300)
        for _ in range(5):  # its lease is kept meanwhile
            await rig.minute()
            rig.time.go_on(60)
        assert await rig.outcome(number) == ("failed", "busy", NOT_STARTED)
        gate.go.set()
        await page
    assert len(bench.connector.sources) == 1


async def test_a_directory_that_hangs_holds_one_thread(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secret_ahead, "read_seconds", 0.05)
    source = await bench.ready("wiki", ENTERED)
    held = HeldThreads().reads(monkeypatch, "read_source_secret_file")
    try:
        async with requests(bench) as rig:
            for _ in range(3):
                found = await rig.ended(await rig.ask(source))
                (step,) = found["result"]["steps"]
                assert step["report"]["failed_code"] == "secret-unavailable"
            assert (await rig.bench.post(source, "test"))["report"]["passed"] is False
            assert len(held.threads) == 1  # the page's too
    finally:
        held.release()


# --- criterion 8: who acts ------------------------------------------------------------------------


async def test_the_identity_that_was_switched_off_meanwhile(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    async with requests(bench) as rig:
        await rig.idle()
        await operator(bench.conn, MCP_NAME, enabled=False)
        number = await put(bench.conn, "queued", **about(source))
        rig.time.go_on(30)
        assert await console_outcome(rig, number) == ("failed", "not_allowed", NOT_STARTED)
    assert bench.connector.sources == []


async def console_outcome(rig: Rig, number: int) -> tuple[str, str | None, list[tuple[str, Any]]]:
    """As :meth:`Rig.outcome`, when the client may not ask any more."""
    await until_ended(rig, number)
    found = (await rig.page("GET", f"/api/requests/{number}")).json()["request"]
    steps = [(each["outcome"], each["code"]) for each in found["result"]["steps"]]
    return found["state"], found["failed_code"], steps


async def until_ended(rig: Rig, number: int) -> None:
    async with asyncio.timeout(30):
        while (await rig.stored(number))["state"] in ("queued", "running"):
            await asyncio.sleep(0.005)


async def test_a_name_that_is_not_on_the_list_of_this_process(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    await operator(bench.conn, "not-listed")
    asked = await put(bench.conn, "queued", **about(source, asked_by="not-listed"))
    other = await confirmed(bench, source, TEST, ENABLE, by="not-listed")
    async with requests(bench) as rig:
        wanted = ("failed", "not_allowed")
        assert await rig.outcome(asked) == (*wanted, NOT_STARTED)
        assert await rig.outcome(other) == (*wanted, NOT_STARTED * 2)
    assert bench.connector.sources == []


async def test_who_confirmed_it_acts_and_not_who_asked(
    bench: Bench, caplog: pytest.LogCaptureFixture
) -> None:
    source = await bench.add("wiki", {})
    number = await confirmed(bench, source)
    caplog.set_level("INFO")
    async with requests(bench) as rig:
        assert (await rig.outcome(number))[0] == "done"
        mine = await rig.ask(source)
        assert (await rig.outcome(mine))[0] == "done"
    found = [
        (each["number"], each["operator"], each["actions"], each["source_id"], each["channel"])
        for each in (getattr(record, "fields", {}) for record in caplog.records)
        if each.get("event") == "step"
    ]
    assert found == [
        (number, OPERATOR, ["test"], source["id"], "mcp"),
        (mine, MCP_NAME, ["test"], source["id"], "mcp"),
    ]


@pytest.mark.parametrize("steps", [[ENABLE], [TEST, ENABLE]])
async def test_a_row_that_says_that_nobody_is_needed(bench: Bench, steps: list[Json]) -> None:
    source = await bench.add("wiki", {})
    number = await put(bench.conn, "queued", **about(source, steps=steps))
    async with requests(bench) as rig:
        wanted = ("failed", "not_confirmed", NOT_STARTED * len(steps))
        assert await rig.outcome(number) == wanted
    assert bench.connector.sources == []
    assert (await bench.detail(source))["state"] != "on"


@pytest.mark.parametrize("person", [False, True])
async def test_a_test_never_takes_the_mark_away(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, person: bool
) -> None:
    """Confirmed or not: no step of a request confirms the settings of a source. No connector is
    built and no file of a credential opened."""
    approved = await bench.ready("wiki", ENTERED)
    source_id = UUID(approved["id"])
    await bench.conn.execute(
        "DELETE FROM source_secret_bindings WHERE source_id = %s", (source_id,)
    )
    await bench.conn.execute("DELETE FROM sources WHERE id = %s", (source_id,))
    await insert_source(bench.conn, "wiki", bench.type, approved["settings"], source_id=source_id)
    source = await bench.detail(approved)
    assert source["unconfirmed"] is True
    opened = HeldThreads().reads(monkeypatch, "read_source_secret_file", "read_secret_file")
    opened.release()
    if person:
        number = await confirmed(bench, source)
    else:
        number = await put(bench.conn, "queued", **about(source))
    async with requests(bench) as rig:
        assert await rig.outcome(number) == ("failed", "changed", [("failed", "changed")])
        assert await marked(bench.conn, source_id)
        assert (opened.threads, bench.connector.sources) == ([], [])
        # The control: the page's own test confirms them, and works.
        await rig.bench.ok("POST", f"/{source['id']}/test", shown_for_a_test(source))
    assert not await marked(bench.conn, source_id)
    assert len(bench.connector.sources) == 1


@pytest.mark.parametrize("how", ["disabled", "off the list"])
async def test_switching_off_ends_a_test_that_is_at_work(bench: Bench, how: str) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate

    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        await rig.minute()
        rig.time.go_on(60)
        await rig.minute()
        assert gate.cancelled == 0  # the first look was a yes
        if how == "disabled":
            await operator(bench.conn, MCP_NAME, enabled=False)
        else:
            rig.reads.operators = rig.reads.operators - {MCP_NAME}
        rig.time.go_on(60)
        wanted = ("failed", "not_allowed", [("unknown", "not_allowed")])
        assert await console_outcome(rig, number) == wanted
        assert gate.cancelled == 1
        gate.go.set()
        assert (await rig.bench.post(source, "test"))["report"]["passed"] is True


async def test_a_catalog_that_is_away_during_a_test(bench: Bench) -> None:
    """Nobody can look whether the one who asked may still act. A test that ends within its lease
    goes on to its end; a longer one ends with the lease."""
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        await rig.minute()
        back = await away(bench, "service_identities")
        for _ in range(2):
            rig.time.go_on(60)
            await rig.time.asleep(5)
        gate.go.set()
        await rig.idle()
        await back()
        assert await rig.outcome(number) == ("done", None, [("done", None)])
        assert gate.cancelled == 0

        longer = bench.connector.hook = Gate()
        number = await rig.ask(source, timeout_seconds=900)
        await longer.reached()
        await rig.minute()
        back = await away(bench, "service_identities")
        for _ in range(4):
            rig.time.go_on(60)
            await rig.time.asleep(5)
        assert longer.cancelled == 0
        rig.time.go_on(60)
        await rig.idle()
        assert longer.cancelled == 1
        await back()
        wanted = ("failed", "unavailable", [("unknown", "unavailable")])
        assert await rig.outcome(number) == wanted


# --- amendment 3: what this version does not know -------------------------------------------------


async def test_steps_that_are_not_known_do_not_end_the_performer(bench: Bench) -> None:
    source = await bench.add("wiki", {})
    wrong: list[tuple[list[Json], int]] = [
        ([{"action": "paint", "colour": "red"}], 1),
        ([{"no": "action"}], 0),
        ([TEST, {"action": 7}], 1),
    ]
    numbers = [await put(bench.conn, "queued", **about(source, steps=each)) for each, _ in wrong]
    good = await put(bench.conn, "queued", **about(source))
    async with requests(bench) as rig:
        assert (await rig.outcome(good))[0] == "done"
        for number, (steps, count) in zip(numbers, wrong, strict=True):
            assert await rig.outcome(number) == ("failed", "invalid", NOT_STARTED * count)
            assert (await rig.get(number))["steps"] == steps
    assert len(bench.connector.sources) == 1


async def test_an_action_that_this_process_does_not_carry_out(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One of a later version, confirmed there: it ends before the first step (M13-18)."""
    source = await bench.add("wiki", {})
    number = await confirmed(bench, source, {"action": "remove"})
    built = RequestSteps.__init__

    def older(self: RequestSteps, *arguments: Any) -> None:
        built(self, *arguments)
        self.actions = {name: do for name, do in self.actions.items() if name != "remove"}

    monkeypatch.setattr(RequestSteps, "__init__", older)
    async with requests(bench) as rig:
        wanted = ("failed", "invalid", NOT_STARTED)
        assert await rig.outcome(number) == wanted
    assert bench.connector.sources == []
    assert (await bench.detail(source))["state"] != "removed"


# --- two processes --------------------------------------------------------------------------------


async def test_two_consoles_carry_a_request_out_once(bench: Bench) -> None:
    source, gate = await bench.add("wiki", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as one, requests(bench) as two:
        await one.idle()
        await two.idle()
        number = await put(bench.conn, "queued", **about(source))
        one.time.go_on(30)
        two.time.go_on(30)
        await gate.reached()
        await until(lambda: one.time.sleeping(30) or two.time.sleeping(30))  # it found none
        gate.go.set()
        assert (await one.outcome(number))[0] == "done"
        await one.idle()
        await two.idle()
    assert len(bench.connector.sources) == 1
