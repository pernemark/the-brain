"""Switching off wins over a setup at every point, and a change after the confirmation stops the
steps (``docs/work/M13-39.md`` criteria 6 and 10). Barriers, not times. Real PostgreSQL and a real
directory for credentials. Synthetic data only."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_request_stop as request_stop
from brain.core import operator_requests
from brain.core.operator_request_stop import COMMAND
from brain.operations import onboard_stop, request_steps_setup
from brain.operations.operator_access import MCP_NAME
from tests.core.operator_request_support import TEST as TEST_ROW
from tests.operations.console_write_support import VALUE
from tests.operations.request_tool_support import Bench, Gate, Json, Rig, requests
from tests.operations.setup_support import (
    ALL,
    APPROVE,
    APPROVE_MOUNTED,
    CREDENTIALS,
    DONE,
    ENABLE,
    MOUNTED,
    TEST,
    A,
    B,
    before,
    confirm,
    confirmed,
    failed,
    mount,
    set_up,
    state_of,
    stored,
)
from tests.operations.support import OPERATOR, operator
from tests.operations.test_off_ends_requests import switched
from tests.operations.test_request_confirm import draft
from tests.operations.test_request_performer import confirmed as confirmed_row
from tests.operations.test_request_performer import until_ended
from tests.operations.unconfirmed_support import second_session, until_a_lock

pytestmark = pytest.mark.anyio


async def switch(rig: Rig, way: str, source: Json) -> None:
    if way in ("command", "unapprove command"):
        run = onboard_stop.disable if way == "command" else onboard_stop.unbind
        async with second_session(rig.bench.url) as conn:  # its own: others look meanwhile
            await run(conn, UUID(source["id"]))
    else:
        name, _, kind = way.partition(" ")
        assert await switched(rig, name, source, client=kind == "tool") == 200


async def ready(bench: Bench, rig: Rig, on: bool) -> Json:
    """A source with a mounted credential: confirmed and on, or a draft."""
    mount(bench)
    if on:
        source = await bench.approve(await bench.add("wiki", MOUNTED))
        switched_on: Json = (await bench.post(source, "enable"))["source"]
        return switched_on
    return await draft(rig, config=MOUNTED)


async def approved(bench: Bench, on: bool) -> Json:
    """Confirmed and approved; on or off."""
    mount(bench)
    source = await bench.approve(await bench.add("wiki", MOUNTED))
    if on:
        source = (await bench.post(source, "enable"))["source"]
    return source


async def queued(rig: Rig, source: Json, *steps: Json) -> int:
    """A request that a person confirmed before, which the performer takes now."""
    await rig.idle()
    number = await confirmed_row(rig.bench, source, *steps)
    rig.time.go_on(30)
    return number


async def ending(rig: Rig, number: int) -> tuple[str, list[tuple[str, Any]]]:
    """How the request ended, as it is shown; a request that switching off ended is ``lost``."""
    async with asyncio.timeout(30):
        while True:  # the page's route: a tool may be at work beside this
            found = (await rig.page("GET", f"/api/requests/{number}")).json()["request"]
            if found["state"] not in ("queued", "running"):
                break
            await asyncio.sleep(0.005)
    steps = [] if found["result"] is None else found["result"]["steps"]
    return found["state"], [(each["outcome"], each["code"]) for each in steps]


POINTS = ("queued", "taken", "testing", "before enable", "after the extend of enable")
STEPS = (APPROVE_MOUNTED, TEST, ENABLE)


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("way", ["disable route", "disable tool", "command"])
@pytest.mark.parametrize("point", POINTS)
async def test_switching_off_wins(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, point: str, way: str, on: bool
) -> None:
    async with requests(bench) as rig:
        source = await ready(bench, rig, on)
        gate, during = Gate(), Gate()
        if point == "queued":
            other = await bench.add("other", {})
            bench.connector.hook = gate
            first = await queued(rig, other, TEST_ROW)
            await gate.reached()
            number = await confirmed(rig, await bench.detail(source), *STEPS)
            assert (await rig.get(number))["state"] == "queued"
            await switch(rig, way, source)
            gate.go.set()
            assert (await rig.outcome(first))[0] == "done"
        else:
            armed = asyncio.Event()

            async def arm() -> None:
                armed.set()

            async def now() -> None:
                await switch(rig, way, source)

            if point == "taken":
                before(rig, "approve", now)
            elif point == "before enable":
                before(rig, "enable", now)
            elif point == "testing":
                bench.connector.hook = during
            else:
                before(rig, "enable", arm)
                real = operator_requests.extend

                async def extended(*args: Any) -> bool:
                    found = await real(*args)
                    if armed.is_set():
                        await gate(None)  # type: ignore[arg-type]
                    return found

                monkeypatch.setattr(request_steps_setup, "extend", extended)
            number = await confirmed(rig, source, *STEPS)
            if point == "testing":
                await during.reached()
                await switch(rig, way, source)
                during.go.set()
            elif point == "after the extend of enable":
                await gate.reached()
                off = asyncio.create_task(switch(rig, way, source))
                await until_a_lock(bench.conn)  # it waits for the source
                gate.go.set()
                await off
        state, steps = await ending(rig, number)
        await rig.idle()
    assert (await state_of(bench, source))[0] is False
    assert state in ("lost", "failed", "done"), (state, steps)
    if state == "done":
        assert point == "after the extend of enable"
    if state == "failed":
        assert steps[-1][0] != "done"
    assert (
        await bench.rows("SELECT 1 FROM jobs WHERE payload->>'source_id' = %s", source["id"]) == []
    )


@pytest.mark.parametrize("way", ["unapprove route", "unapprove tool", "unapprove command"])
@pytest.mark.parametrize("point", ["before approve", "after the extend of approve"])
async def test_taking_the_approval_away_wins(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, point: str, way: str
) -> None:
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=True)
        gate, armed = Gate(), asyncio.Event()

        async def now() -> None:
            await switch(rig, way, source)

        async def arm() -> None:
            armed.set()

        real = operator_requests.extend

        async def extended(*args: Any) -> bool:
            found = await real(*args)
            if armed.is_set():
                armed.clear()
                await gate(None)  # type: ignore[arg-type]
            return found

        monkeypatch.setattr(request_steps_setup, "extend", extended)
        before(rig, "approve", now if point == "before approve" else arm)
        number = await confirmed(rig, source, APPROVE_MOUNTED, TEST)
        if point != "before approve":
            await gate.reached()
            off = asyncio.create_task(switch(rig, way, source))
            await until_a_lock(bench.conn)
            gate.go.set()
            await off
        await ending(rig, number)
        await rig.idle()
    assert (await state_of(bench, source))[1] is False


@pytest.mark.parametrize("action", ["approve", "enable"])
async def test_ending_by_name_does_not_count_a_step_that_commits(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """The lease is extended in the transaction of the step, so the row of the request is held: who
    ends the requests of who confirmed is held up, and is never told of a request that goes on."""
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=False)
        gate, armed = Gate(), asyncio.Event()

        async def arm() -> None:
            armed.set()

        real = operator_requests.extend

        async def extended(*args: Any) -> bool:
            found = await real(*args)
            if armed.is_set():
                armed.clear()
                await gate(None)  # type: ignore[arg-type]
            return found

        monkeypatch.setattr(request_steps_setup, "extend", extended)
        before(rig, action, arm)
        number = await confirmed(rig, source, *STEPS)
        await gate.reached()
        async with second_session(bench.url) as conn, conn.transaction():
            ended = await request_stop.end_or_go_on(
                conn, request_stop.in_name(OPERATOR), left=COMMAND
            )
        gate.go.set()
        await ending(rig, number)
        await rig.idle()
    on, approval = await state_of(bench, source)
    done = on if action == "enable" else approval
    # Either the ending counted the request and the step did nothing, or the other way round.
    assert bool(ended.count) is not done, (ended.count, ended.error, done)


async def test_what_is_still_to_come_of_a_request_without_enable(bench: Bench) -> None:
    """A source that was on: approve is ``changed_since``; a test goes on."""
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=True)

        async def off() -> None:
            await switch(rig, "disable route", source)

        before(rig, "approve", off)
        number = await confirmed(rig, source, APPROVE_MOUNTED, TEST)
        found = await rig.outcome(number)
    assert found == ("failed", "changed_since", [failed("changed_since"), ("not_started", None)])


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_only_a_test_goes_on_after_switching_off(bench: Bench, on: bool) -> None:
    async with requests(bench) as rig:
        source = await approved(bench, on)

        async def off() -> None:
            await switch(rig, "disable route", source)

        before(rig, "test", off)
        number = await queued(rig, source, TEST_ROW)
        assert await rig.outcome(number) == ("done", None, [DONE])


async def test_switching_off_what_is_off_stops_nothing(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=False)

        async def off() -> None:
            await switch(rig, "disable route", source)

        before(rig, "approve", off)
        number = await confirmed(rig, source, APPROVE_MOUNTED, TEST)
        assert await rig.outcome(number) == ("done", None, [DONE, DONE])


@pytest.mark.parametrize(
    "steps", [[TEST_ROW], [CREDENTIALS, TEST_ROW]], ids=["test", "with credentials"]
)
async def test_a_request_without_approve_goes_on_without_the_approval(
    bench: Bench, steps: list[Json]
) -> None:
    async with requests(bench) as rig:
        source = await bench.ready("wiki", A)

        async def away() -> None:
            await switch(rig, "unapprove route", source)

        before(rig, steps[0]["action"], away)
        number = await queued(rig, await bench.detail(source), *steps)
        _, code, found = await rig.outcome(number)
    # It is not stopped: a test then finds that the credential may not be read.
    assert code not in ("changed_since", "stopped")
    assert [outcome for outcome, _ in found].count("not_started") == 0


# --- who confirmed it, who asked ------------------------------------------------------------------


async def test_the_person_disabled_and_enabled_again_during_the_test(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=False)
        gate = Gate()
        bench.connector.hook = gate
        number = await confirmed(rig, source, *STEPS)
        await gate.reached()
        await operator(bench.conn, OPERATOR, enabled=False)
        async with bench.conn.transaction():
            await request_stop.end_or_go_on(
                bench.conn, request_stop.in_name(OPERATOR), left=COMMAND
            )
        await operator(bench.conn, OPERATOR, enabled=True)
        gate.go.set()
        await ending(rig, number)
        await rig.idle()
    assert (await state_of(bench, source))[0] is False


async def test_the_client_that_asked_may_be_switched_off(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=False)
        number = await set_up(rig, source, *STEPS)
        await confirm(rig, number)
        await operator(bench.conn, MCP_NAME, enabled=False)
        await until_ended(rig, number)
        row = await rig.stored(number)
    assert row["state"] == "done", row
    assert (await state_of(bench, source)) == (True, True)


# --- what happened after the confirmation ---------------------------------------------------------


async def test_an_edit_that_changes_nothing_stops_nothing(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await ready(bench, rig, on=False)
        again = bench.edit_by_a_client(source, MOUNTED)

        async def nothing() -> None:
            for _ in range(3):
                await rig.both.ok("edit_source", source=source["id"], **again)

        for step in ("approve", "test", "enable"):
            before(rig, step, nothing)
        number = await confirmed(rig, source, *STEPS)
        assert await rig.outcome(number) == ("done", None, [DONE] * 3)


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("action", ["credentials", "approve", "enable"])
async def test_a_change_that_was_taken_back(bench: Bench, action: str, on: bool) -> None:
    async with requests(bench) as rig:
        if on:
            source = await bench.ready("wiki", A, on=True)
        else:
            source = await draft(rig, config=A)

        async def there_and_back() -> None:
            await bench.edited(await bench.detail(source), B)
            await bench.edited(await bench.detail(source), A)

        before(rig, action, there_and_back)
        number = await confirmed(rig, await bench.detail(source))
        state, code, steps = await rig.outcome(number)
    assert (state, code) == ("failed", "changed_since")
    index = [step["action"] for step in ALL].index(action)
    assert steps[index] == failed("changed_since")
    # An edit leaves the switch as it is, and no step of the request turned it.
    assert (await state_of(bench, source))[0] is on


@pytest.mark.parametrize("steps", [ALL, (APPROVE,)], ids=["four steps", "approve alone"])
async def test_the_value_typed_for_other_settings_reaches_nobody(
    bench: Bench, steps: tuple[Json, ...]
) -> None:
    """Confirmed for A, changed to B, a value typed for B, changed back to A."""
    async with requests(bench) as rig:
        source = await draft(rig, config=A)

        async def elsewhere() -> None:
            await bench.edited(await bench.detail(source), B)
            await bench.store(await bench.detail(source), "typed-for-b")
            await bench.edited(await bench.detail(source), A)

        before(rig, steps[0]["action"], elsewhere)
        number = await confirmed(rig, source, *steps)
        assert (await rig.outcome(number))[1] == "changed_since"
    assert bench.connector.sources == []
    assert await bench.rows("SELECT 1 FROM source_secret_bindings") == []
    assert await bench.job_reads(source, "credential_ref") is None


async def test_the_same_before_the_confirmation(bench: Bench) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await set_up(rig, source)
        await stored(bench, source)
        seen = await rig.read(number)
        await bench.edited(await bench.detail(source), B)
        await bench.store(await bench.detail(source), "typed-for-b")
        await bench.edited(await bench.detail(source), A)
        status, error = await rig.confirm(seen)
        assert (status, error["code"]) == (409, "changed")
        anew = await rig.read(number)
        assert anew["credentials"][0]["settings_since"] == "unknown"
    assert bench.connector.sources == []


async def test_the_credential_of_the_screen(bench: Bench) -> None:
    """The control of the two above: what was typed for A is what the job reads."""
    async with requests(bench) as rig:
        source = await draft(rig, config=A)
        number = await confirmed(rig, source)
        assert (await rig.outcome(number))[0] == "done"
    assert await bench.job_reads(source, "credential_ref") == VALUE
