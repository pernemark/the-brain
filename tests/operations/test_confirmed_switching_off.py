"""A switching off is final (``docs/work/M13-25.md`` decision 7, criterion 9): it ends what is
queued or under way and would undo it, for an operator identity and for a collection, by the
command and by a request. A step is held before and after it extends its lease. "Off" is read back
over another connection. Real PostgreSQL, synthetic data.

Mutations: the queued opposite left in the queue; looked for only when something changes; the
statement for ``queued`` rows alone; the identity's or the collection's row locked before the
request; ``extend`` in a transaction before that of the write."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_requests
from brain.operations import identity_commands, request_operator_steps, retire_commands
from brain.operations.request_operator_steps import OperatorSteps
from tests.core.operator_request_support import put, update
from tests.operations.confirmed_support import (
    DONE,
    HELPER,
    NAMES,
    QUEUED,
    collection,
    identity,
    in_queue,
    retired,
)
from tests.operations.request_tool_support import Bench, Json, Rig, requests
from tests.operations.support import operator

pytestmark = pytest.mark.anyio

LOST = "lost"
ADD = {"action": "operator_add", "name": HELPER}
ENABLE = {"action": "operator_enable", "name": HELPER}
DISABLE = {"action": "operator_disable", "name": HELPER}
RETIRE = {"action": "retire", "collection": "A"}
REINSTATE = {"action": "reinstate", "collection": "A"}
STOPPED = ("failed", "stopped", [("failed", "stopped")])


class Barrier:
    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.go = asyncio.Event()

    async def wait(self) -> None:
        self.reached.set()
        await self.go.wait()

    async def arrived(self) -> None:
        async with asyncio.timeout(30):
            await self.reached.wait()


def before_the_step(monkeypatch: pytest.MonkeyPatch) -> Barrier:
    """After the commit of ``take``, before the step's transaction."""
    barrier, carried = Barrier(), OperatorSteps._carried

    async def held(self: OperatorSteps, *args: Any) -> Any:
        await barrier.wait()
        return await carried(self, *args)

    monkeypatch.setattr(OperatorSteps, "_carried", held)
    return barrier


def after_the_extend(
    monkeypatch: pytest.MonkeyPatch, then: Callable[[Any, int], Any] | None = None
) -> Barrier:
    """In the step's transaction, its lease extended and nothing written yet."""
    barrier, real = Barrier(), operator_requests.extend

    async def held(conn: Any, number: int, performer: str) -> bool:
        found = await real(conn, number, performer)
        if then is not None:
            await then(conn, number)
        await barrier.wait()
        return found

    monkeypatch.setattr(request_operator_steps, "extend", held)
    return barrier


async def disabled_by_command(bench: Bench, name: str = HELPER) -> identity_commands.Fields | str:
    async with await bench.connection() as conn:
        try:
            return await identity_commands.disable(conn, name)
        except identity_commands.Refused as refused:
            return refused.code


async def retired_by_command(bench: Bench) -> None:
    async with await bench.connection() as conn:
        await retire_commands.retire(conn, "wiki", "A")


async def state(rig: Rig, number: int) -> str:
    return str((await rig.get(number))["state"])


async def a_source(bench: Bench, *, gone: bool = False) -> Json:
    source = await bench.add("wiki", {})
    await collection(bench, source)
    if gone:
        await retired_by_command(bench)
    return source


async def helper(bench: Bench, enabled: bool | None) -> None:
    if enabled is not None:
        await operator(bench.conn, HELPER, enabled=enabled)


async def quiet(rig: Rig) -> None:
    rig.performer.wake()
    await rig.idle()


# --- after a restore ------------------------------------------------------------------------------


async def test_a_restored_queue_carries_nothing_out(bench: Bench) -> None:
    await helper(bench, False)
    source = await bench.add("wiki", {})
    removal = await in_queue(bench, source, {"action": "remove"})
    switch = await in_queue(bench, None, ENABLE)
    assert await operator_requests.abandon_queued(bench.conn) == 2
    async with requests(bench, operator_identities=NAMES) as rig:
        await quiet(rig)
        assert [await state(rig, each) for each in (removal, switch)] == [LOST, LOST]
        assert (await bench.detail(source))["state"] != "removed"
        assert await identity(bench) is False


# --- what is queued -------------------------------------------------------------------------------


@pytest.mark.parametrize(("opposite", "enabled"), [(ENABLE, True), (ENABLE, False), (ADD, None)])
@pytest.mark.parametrize("by", ["command", "request"])
async def test_a_queued_switching_on_of_an_operator_is_ended(
    bench: Bench, by: str, opposite: Json, enabled: bool | None
) -> None:
    await helper(bench, enabled)
    async with requests(bench, performs=False, operator_identities=NAMES) as rig:
        off = None if by == "command" else await in_queue(bench, None, DISABLE)
        queued = await in_queue(bench, None, opposite)
        waits = await put(bench.conn, "waiting", steps=[opposite])
        if by == "command":
            await disabled_by_command(bench)
    async with requests(bench, operator_identities=NAMES) as rig:
        await quiet(rig)
        assert await state(rig, queued) == LOST
        assert await state(rig, waits) == "waiting"
        if off is not None:
            expected = DONE if enabled is not None else None
            found = await rig.outcome(off)
            assert found == expected or (expected is None and found[0] == "failed")
        assert await identity(bench) is (None if enabled is None else False)


@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("by", ["command", "request"])
async def test_a_queued_reinstatement_is_ended(bench: Bench, by: str, gone: bool) -> None:
    async with requests(bench, performs=False) as rig:
        source = await a_source(bench, gone=gone)
        off = None if by == "command" else await in_queue(bench, source, RETIRE)
        queued = await in_queue(bench, source, REINSTATE)
        if by == "command":
            await retired_by_command(bench)
    async with requests(bench) as rig:
        await quiet(rig)
        assert await state(rig, queued) == LOST
        if off is not None:
            assert await rig.outcome(off) == DONE
        assert await retired(bench, source)


# --- what was taken -------------------------------------------------------------------------------


@pytest.mark.parametrize(("step", "enabled"), [(ENABLE, False), (ADD, None)])
async def test_an_operator_is_disabled_before_the_step_extends(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, step: Json, enabled: bool | None
) -> None:
    await helper(bench, enabled)
    barrier = before_the_step(monkeypatch)
    async with requests(bench, performs=False, operator_identities=NAMES):
        number = await in_queue(bench, None, step)
    async with requests(bench, operator_identities=NAMES) as rig:
        await barrier.arrived()
        found = await disabled_by_command(bench)
        assert (found == "unknown") is (enabled is None)
        barrier.go.set()
        await rig.ended(number)
        assert await state(rig, number) in (LOST, "failed")
        assert await identity(bench) is (None if enabled is None else False)


async def test_a_collection_is_retired_before_the_step_extends(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with requests(bench, performs=False):
        source = await a_source(bench, gone=True)
        number = await in_queue(bench, source, REINSTATE)
    barrier = before_the_step(monkeypatch)
    async with requests(bench) as rig:
        await barrier.arrived()
        await retired_by_command(bench)
        barrier.go.set()
        await rig.ended(number)
        assert await state(rig, number) in (LOST, "failed")
        assert await retired(bench, source)


async def later_waits_and_wins(barrier: Barrier, act: Any) -> Any:
    """``act`` waits for the step's transaction, which then commits, and comes after it."""
    await barrier.arrived()
    later = asyncio.create_task(act)
    await asyncio.sleep(0.2)
    assert not later.done()
    barrier.go.set()
    async with asyncio.timeout(30):
        return await later


@pytest.mark.parametrize(("step", "enabled"), [(ENABLE, False), (ADD, None)])
async def test_an_operator_is_disabled_after_the_step_has_extended(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, step: Json, enabled: bool | None
) -> None:
    await helper(bench, enabled)
    async with requests(bench, performs=False, operator_identities=NAMES):
        number = await in_queue(bench, None, step)
    barrier = after_the_extend(monkeypatch)
    async with requests(bench, operator_identities=NAMES) as rig:
        found = await later_waits_and_wins(barrier, disabled_by_command(bench))
        assert not isinstance(found, str), found
        await rig.ended(number)
        assert await identity(bench) is False


async def test_a_collection_is_retired_after_the_step_has_extended(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with requests(bench, performs=False):
        source = await a_source(bench, gone=True)
        number = await in_queue(bench, source, REINSTATE)
    barrier = after_the_extend(monkeypatch)
    async with requests(bench) as rig:
        await later_waits_and_wins(barrier, retired_by_command(bench))
        await rig.ended(number)
        assert await retired(bench, source)


async def test_a_lease_that_is_over_by_the_clock_and_not_committed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nearly_over(conn: Any, number: int) -> None:
        await conn.execute(
            "UPDATE operator_requests SET lease_until = clock_timestamp() "
            "+ interval '20 milliseconds' WHERE number = %s",
            (number,),
        )
        await asyncio.sleep(0.05)

    await helper(bench, False)
    async with requests(bench, performs=False, operator_identities=NAMES):
        number = await in_queue(bench, None, ENABLE)
    barrier = after_the_extend(monkeypatch, nearly_over)
    async with requests(bench, operator_identities=NAMES) as rig:
        await later_waits_and_wins(barrier, disabled_by_command(bench))
        await rig.ended(number)
        assert await identity(bench) is False


# --- what is left alone ---------------------------------------------------------------------------


@pytest.mark.parametrize("over", ["waiting", "expired", "lost"])
async def test_what_cannot_act_stays_as_it_is(bench: Bench, over: str) -> None:
    number = await put(bench.conn, over, steps=[ADD])
    before = await bench.rows("SELECT r::text FROM operator_requests AS r")
    async with await bench.connection() as conn:
        with pytest.raises(identity_commands.Refused) as refused:
            await identity_commands.disable(conn, HELPER)
    assert (refused.value.code, refused.value.stopped_add) == ("unknown", False)
    assert await bench.rows("SELECT r::text FROM operator_requests AS r") == before
    assert number


async def test_an_unknown_name_is_refused_and_its_addition_ended(bench: Bench) -> None:
    async with requests(bench, performs=False, operator_identities=NAMES):
        queued = await in_queue(bench, None, ADD)
    async with await bench.connection() as conn:
        with pytest.raises(identity_commands.Refused) as refused:
            await identity_commands.disable(conn, HELPER)
    assert (refused.value.code, refused.value.stopped_add) == ("unknown", True)
    async with requests(bench, operator_identities=NAMES) as rig:
        await quiet(rig)
        assert await state(rig, queued) == LOST
    assert await identity(bench) is None


# --- a row that somebody holds --------------------------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_held_identity_is_never_said_to_be_disabled(bench: Bench, enabled: bool) -> None:
    await helper(bench, enabled)
    async with await bench.connection() as other, other.transaction():
        await other.execute(
            "SELECT 1 FROM service_identities WHERE name = %s FOR UPDATE", (HELPER,)
        )
        async with await bench.connection() as conn:
            with pytest.raises(identity_commands.NotEnded):
                await identity_commands.disable(conn, HELPER)
        changes: dict[str, Any] = {"operator_timeout_seconds": 2, "operator_identities": NAMES}
        async with requests(bench, performs=False, **changes):
            number = await in_queue(bench, None, DISABLE)
        async with requests(bench, **changes) as rig:
            found = await rig.ended(number)
            assert found["state"] != "done", found


# --- a command that switches off who confirmed (amendment of 2026-12-25, point 2) ----------------


def before_the_extend(monkeypatch: pytest.MonkeyPatch) -> Barrier:
    """In the step's transaction, every row that it needs locked and the lease not yet extended."""
    barrier, real = Barrier(), operator_requests.extend

    async def held(conn: Any, number: int, performer: str) -> bool:
        await barrier.wait()
        return await real(conn, number, performer)

    monkeypatch.setattr(request_operator_steps, "extend", held)
    return barrier


@pytest.mark.parametrize(
    ("first", "queued_after"), [(DISABLE, ENABLE), (RETIRE, REINSTATE)], ids=["operator", "retire"]
)
async def test_no_deadlock_with_the_command_that_switches_off_who_confirmed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, first: Json, queued_after: Json
) -> None:
    confirmer = "confirmer"
    names = [*NAMES, confirmer]
    await operator(bench.conn, confirmer)
    collection_steps = first is RETIRE
    await helper(bench, None if collection_steps else True)
    async with requests(bench, performs=False, operator_identities=names):
        source = await a_source(bench) if collection_steps else None
        about: dict[str, Any] = {"source_id": None, "settings_digest": None}
        if source is not None:
            about = {
                "source_id": UUID(source["id"]),
                "settings_digest": source["settings_digest"],
            }
        # The lower number is confirmed only once the step of the higher one holds its rows.
        queued = await put(bench.conn, "waiting", steps=[queued_after], **about)
        working = await in_queue(bench, source, first, by=confirmer)
    barrier = after_the_extend(monkeypatch)
    async with requests(bench, operator_identities=names) as rig:
        await barrier.arrived()
        await update(bench.conn, queued, QUEUED, confirmer)
        # A deadlock would fail the command or the step: both end well, at the first try.
        later = asyncio.create_task(disabled_by_command(bench, confirmer))
        await asyncio.sleep(0.2)
        assert not later.done()
        barrier.go.set()
        async with asyncio.timeout(30):
            await later
        assert await rig.outcome(working) == DONE
        await quiet(rig)
        assert await identity(bench, confirmer) is False
        assert await state(rig, queued) != "done"
        if source is not None:
            assert await retired(bench, source)


# --- a step that is held past the limit of the command ----------------------------------------


def after_the_write(monkeypatch: pytest.MonkeyPatch) -> Barrier:
    """In the step's transaction, the identity written and nothing committed."""
    barrier, real = Barrier(), identity_commands.enable

    async def held(conn: Any, name: str, listed: Any, step: Any = None) -> Any:
        found = await real(conn, name, listed, step)
        if step is not None:
            await barrier.wait()
        return found

    monkeypatch.setattr(identity_commands, "enable", held)
    return barrier


@pytest.mark.parametrize("held_at", [after_the_extend, after_the_write], ids=["before", "after"])
async def test_a_step_held_past_the_limit_is_never_said_to_be_off(
    bench: Bench,
    monkeypatch: pytest.MonkeyPatch,
    held_at: Callable[[pytest.MonkeyPatch], Barrier],
) -> None:
    await helper(bench, False)
    async with requests(bench, performs=False, operator_identities=NAMES):
        number = await in_queue(bench, None, ENABLE)
    barrier = held_at(monkeypatch)
    async with requests(bench, operator_identities=NAMES) as rig:
        await barrier.arrived()
        with pytest.raises(identity_commands.NotEnded):
            await disabled_by_command(bench)
        barrier.go.set()
        await rig.ended(number)
        found = await disabled_by_command(bench)
        assert not isinstance(found, str), found
        assert await identity(bench) is False
