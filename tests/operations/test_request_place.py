"""One connection test at a time, and who goes first, once a person can confirm a request
(``docs/work/M13-18.md`` criteria 8 to 10 and the sentences of criterion 18). Real PostgreSQL, one
or two apps; the time is the test's. Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest

from brain.operations import request_steps
from brain.operations.operator_access import MCP_NAME
from brain.operations.request_steps import RequestSteps
from tests.core.operator_request_support import OTHER_DIGEST
from tests.operations.console_write_support import ENTERED, posted
from tests.operations.request_tool_support import Bench, Gate, Json, Rig, requests, until
from tests.operations.support import OPERATOR, UNAVAILABLE_BODY, operator
from tests.operations.test_console_write_leaks import Records, capture
from tests.operations.test_request_confirm import DONE, A, B, asks, by_hand, draft, says, used
from tests.operations.test_request_performer import (
    NOT_STARTED,
    confirmed,
    console_outcome,
    counted,
)
from tests.operations.unconfirmed_support import Held

pytestmark = pytest.mark.anyio
__all__ = ["capture"]

GAVE_WAY = ("failed", "gave_way", [("failed", "gave_way")])


@dataclass
class Gates:
    """A gate for the connector of each source."""

    of: dict[str, Gate] = field(default_factory=dict)

    async def __call__(self, used: Any) -> None:
        if str(used.id) in self.of:
            await self.of[str(used.id)](used)

    def at(self, source: Json, gate: Gate | None = None) -> Gate:
        found = self.of[source["id"]] = gate or Gate()
        return found


@pytest.fixture
def gates(bench: Bench) -> Gates:
    bench.connector.hook = found = Gates()
    return found


@asynccontextmanager
async def processes(bench: Bench) -> AsyncIterator[tuple[Rig, Rig]]:
    """The console that carries out, and a second one that does not, as with another host."""
    async with requests(bench) as rig, requests(bench, performs=False) as other:
        yield rig, other


async def yes(rig: Rig, number: int) -> None:
    """A person reads the request in this console, and confirms it."""
    assert await says(rig, await rig.read(number)) == (202, "queued")


# --- criterion 8: a client's test gives way to a confirmed request --------------------------------


@pytest.mark.parametrize("where", ["this process", "another process"])
async def test_a_clients_test_gives_way_to_a_confirmed_one(
    bench: Bench, gates: Gates, where: str
) -> None:
    """It is over before the other's connector is built, also one that takes long to stop."""
    source = await bench.add("wiki", B)
    over = asyncio.Event()
    first = gates.at(source, Gate(over=over))
    async with counted(bench) as at_work, processes(bench) as (rig, elsewhere):
        wanted = await draft(rig)
        second = gates.at(wanted)
        waits = await asks(rig, wanted)
        number = await rig.ask(source)
        await first.reached()
        await rig.minute()
        if where == "this process":
            await yes(rig, waits)
        else:
            await yes(elsewhere, waits)
            for _ in range(5):  # nobody woke this one
                await rig.read(waits)
            assert first.cancelled == 0
            rig.time.go_on(60)
        await until(lambda: first.cancelled == 1)
        for _ in range(20):
            await rig.read(waits)
        # It has the place until it has ended, whoever wants it.
        assert (second.entered.is_set(), used(bench)) == (False, [B])
        assert (await rig.stored(waits))["state"] == "queued"
        over.set()
        await second.reached()
        assert await rig.outcome(number) == GAVE_WAY
        second.go.set()
        assert await rig.outcome(waits) == DONE
    assert (second.cancelled, max(at_work), at_work[-1]) == (0, 1, 0)
    assert used(bench) == [B, A]


async def test_one_that_waits_for_the_page_gives_way_too(bench: Bench, gates: Gates) -> None:
    source, other = await bench.add("wiki", B), await bench.add("other", {})
    page_gate = gates.at(other)
    async with counted(bench) as at_work, requests(bench) as rig:
        waits = await asks(rig, await draft(rig))
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await page_gate.reached()
        number = await rig.ask(source)
        await rig.time.asleep(300)
        await yes(rig, waits)
        assert await rig.outcome(number) == ("failed", "gave_way", NOT_STARTED)
        # The confirmed one waits for the page's, which gives way to nobody.
        await rig.time.asleep(300)
        rig.time.go_on(299)
        assert (await rig.stored(waits))["state"] == "running"
        assert (page_gate.cancelled, len(used(bench))) == (0, 1)
        page_gate.go.set()
        assert (await page)["report"]["passed"] is True
        assert await rig.outcome(waits) == DONE
    assert max(at_work) == 1
    assert used(bench) == [{}, A]


@pytest.mark.parametrize("when", ["before its look", "during its look", "after its look"])
async def test_one_that_was_taken_and_has_not_begun_gives_way(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    source = await bench.add("wiki", B)
    async with counted(bench) as at_work, requests(bench) as rig:
        waits = await asks(rig, await draft(rig))
        await rig.idle()
        held: Held
        if when == "before its look":
            held = _Before(monkeypatch)
        elif when == "during its look":  # it has read "no", and has not said so
            held = Held(monkeypatch, request_steps, "confirmed_queued")
        else:  # with the place, and the lock of its source
            held = Held(monkeypatch, request_steps, "locked_source")
        number = await rig.ask(source)
        await until(lambda: held.reached)
        assert (await rig.stored(number))["state"] == "running"
        await yes(rig, waits)
        if when != "after its look":  # there it is cancelled
            held.release()
        assert await rig.outcome(number) == ("failed", "gave_way", NOT_STARTED)
        assert await rig.outcome(waits) == DONE
    assert max(at_work) == 1
    assert used(bench) == [A]


class _Before(Held):
    """The first look of a test stops before it asks."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reached = self.go = False
        real = RequestSteps._confirmed_waits

        async def holding(*args: Any) -> bool:
            if not self.reached:
                self.reached = True
                await self._until(lambda: self.go)
            return await real(*args)

        monkeypatch.setattr(RequestSteps, "_confirmed_waits", holding)


@pytest.mark.parametrize("which", ["its first look", "a later look"])
async def test_a_look_that_fails_is_no_yes(
    bench: Bench, gates: Gates, monkeypatch: pytest.MonkeyPatch, capture: Records, which: str
) -> None:
    source = await bench.add("wiki", B)
    gate, failed = gates.at(source), 0

    async def away(*_: object) -> bool:
        nonlocal failed
        failed += 1
        raise OSError("canary")

    def looks() -> list[Any]:
        fields = [record.fields for record in capture.records if hasattr(record, "fields")]
        return [each for each in fields if each.get("event") == "look_failed"]

    async with processes(bench) as (rig, elsewhere):
        waits = await asks(rig, await draft(rig))
        await rig.idle()
        if which == "its first look":
            monkeypatch.setattr(request_steps, "confirmed_queued", away)
        number = await rig.ask(source)
        await gate.reached()
        monkeypatch.setattr(request_steps, "confirmed_queued", away)
        await yes(elsewhere, waits)
        before = failed
        for n in range(1, 4):
            await rig.minute()
            rig.time.go_on(60)
            await until(lambda n=n: len(looks()) == before + n)  # type: ignore[misc]
        assert gate.cancelled == 0
        gate.go.set()
        assert await rig.outcome(number) == DONE
        assert await rig.outcome(waits) == DONE
    assert looks() == [{"event": "look_failed", "error": "HTTPException"}] * failed
    assert "canary" not in "".join(capture.texts)


async def test_a_confirmed_one_waits_five_minutes_for_the_page(bench: Bench, gates: Gates) -> None:
    other = await bench.add("other", {})
    gate = gates.at(other)
    async with requests(bench) as rig:
        waits = await asks(rig, await draft(rig))
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await gate.reached()
        await yes(rig, waits)
        await rig.time.asleep(300)
        for _ in range(5):  # its lease is kept meanwhile
            assert (await rig.stored(waits))["state"] == "running"
            await rig.time.asleep(60)
            rig.time.go_on(60)
        assert await rig.outcome(waits) == ("failed", "busy", NOT_STARTED)
        assert gate.cancelled == 0
        gate.go.set()
        await page
    assert used(bench) == [{}]


async def test_a_confirmed_one_gives_way_to_nobody(bench: Bench, gates: Gates) -> None:
    """Not to the page's button, which is refused, nor to a second confirmed one."""
    other = await bench.add("other", {})
    async with counted(bench) as at_work, requests(bench) as rig:
        source, later = await draft(rig), await draft(rig, "later", B)
        gate = gates.at(source)
        number, second = await asks(rig, source), await asks(rig, later)
        await yes(rig, number)
        await gate.reached()
        answer = await rig.bench.send("POST", f"/{other['id']}/test", posted(other, "test"))
        assert (answer.status_code, answer.content) == (503, UNAVAILABLE_BODY)
        await yes(rig, second)
        assert not rig.time.sleeping(300)
        for _ in range(3):
            await rig.time.asleep(60)
            rig.time.go_on(60)
            await rig.read(second)
        assert (gate.cancelled, (await rig.stored(second))["state"]) == (0, "queued")
        gate.go.set()
        assert await rig.outcome(number) == DONE
        assert await rig.outcome(second) == DONE
    assert max(at_work) == 1
    assert used(bench) == [A, B]


async def test_a_clients_test_does_not_give_way_to_a_clients(bench: Bench, gates: Gates) -> None:
    source, other = await bench.add("wiki", A), await bench.add("other", B)
    gate = gates.at(source)
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        second = await rig.ask(other)
        await asks(rig, await draft(rig))  # nor to one that only waits for a person
        for _ in range(3):
            await rig.minute()
            rig.time.go_on(60)
        await rig.minute()
        assert (gate.cancelled, (await rig.stored(second))["state"]) == (0, "queued")
        gate.go.set()
        assert await rig.outcome(number) == DONE
        assert await rig.outcome(second) == DONE
    assert used(bench) == [A, B]


# --- criterion 9: the confirmed one first ---------------------------------------------------------


async def test_the_confirmed_one_goes_before_an_older_one(bench: Bench) -> None:
    source = await bench.add("wiki", B)
    async with requests(bench, performs=False) as rig:
        older = await rig.ask(source)
        number = await asks(rig, await draft(rig))
        await yes(rig, number)
        assert older < number
    async with requests(bench) as rig:
        assert await rig.outcome(number) == DONE
        assert await rig.outcome(older) == DONE
    assert used(bench) == [A, B]


# --- criterion 10: who acts -----------------------------------------------------------------------


@pytest.mark.parametrize("name", [OPERATOR, MCP_NAME])
async def test_an_identity_that_is_switched_off_before_the_step(bench: Bench, name: str) -> None:
    """Who confirmed it acts. Who asked has no part in it any more: the person has seen all that it
    does."""
    async with processes(bench) as (rig, elsewhere):
        number = await asks(rig, await draft(rig))
        await rig.idle()
        await yes(elsewhere, number)
        await operator(bench.conn, name, enabled=False)
        rig.time.go_on(30)
        if name == OPERATOR:
            assert await rig.outcome(number) == ("failed", "not_allowed", NOT_STARTED)
        else:
            assert await console_outcome(rig, number) == DONE
    assert used(bench) == ([] if name == OPERATOR else [A])


async def test_a_confirmed_row_about_a_source_nobody_confirmed(bench: Bench) -> None:
    """Rows put there by the owner of the table: no step takes the mark away, or goes on for it."""
    config = {**A, **ENTERED}
    async with requests(bench, performs=False) as rig:
        source = await draft(rig, config=config)
    unconfirmed = "SELECT unconfirmed FROM sources WHERE id = %s"
    number = await confirmed(bench, source)
    async with requests(bench) as rig:
        assert await rig.outcome(number) == ("failed", "changed", [("failed", "changed")])
        assert await bench.rows(unconfirmed, UUID(source["id"])) == [(True,)]
    assert used(bench) == []


async def test_a_confirmed_row_with_the_digest_of_other_settings(bench: Bench) -> None:
    source = await bench.add("wiki", A)
    number = await confirmed(bench, {**source, "settings_digest": OTHER_DIGEST})
    async with requests(bench) as rig:
        assert await rig.outcome(number) == ("failed", "changed", [("failed", "changed")])
    assert used(bench) == []


# --- criterion 18: how a confirmed test is ended --------------------------------------------------


async def test_switching_the_source_off_does_not_end_a_confirmed_test(
    bench: Bench, gates: Gates
) -> None:
    source = await bench.ready("wiki", {**A, **ENTERED}, on=True)
    gate = gates.at(source)
    async with requests(bench) as rig:
        number = await by_hand(bench, source)
        await yes(rig, number)
        await gate.reached()
        await bench.post(await bench.detail(source), "disable")
        await bench.rows("DELETE FROM source_secret_bindings WHERE source_id = %s", source["id"])
        for _ in range(3):
            await rig.time.asleep(60)
            rig.time.go_on(60)
        await rig.time.asleep(60)
        assert gate.cancelled == 0
        gate.go.set()
        assert await rig.outcome(number) == DONE
        found = await bench.detail(source)
        assert (found["state"], found["credential_state"]) == ("draft", "unapproved")


@pytest.mark.parametrize("name", [OPERATOR, MCP_NAME])
async def test_switching_off_who_confirmed_ends_a_confirmed_test(
    bench: Bench, gates: Gates, name: str
) -> None:
    """It is looked at each minute. Whoever asked has no part in it."""
    async with requests(bench) as rig:
        source = await draft(rig)
        gate = gates.at(source)
        number = await asks(rig, source)
        await yes(rig, number)
        await gate.reached()
        await operator(bench.conn, name, enabled=False)
        await rig.time.asleep(60)
        rig.time.go_on(60)
        if name == OPERATOR:
            wanted = ("failed", "not_allowed", [("unknown", "not_allowed")])
            assert await rig.outcome(number) == wanted
            assert gate.cancelled == 1
        else:
            await rig.time.asleep(60)  # it has looked
            assert gate.cancelled == 0
            gate.go.set()
            assert await console_outcome(rig, number) == DONE
