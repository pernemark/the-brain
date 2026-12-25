"""The loop that carries out the requests of an operator (M13-21 criteria 2, 3, 5 and 9), with a
``carry_out`` and a time of the test. Real PostgreSQL, synthetic data.

Mutations: ``needs_person_again`` left out, ``decided_by`` not looked at, the action looked at by
the channel of the row; carried out before the commit of ``take`` is known; the lease counted from
the answer of ``extend``, and of ``take``; ``InvalidSteps`` ending the loop; ``may_act`` left out,
asked for the asker, and taken as yes when it could not be asked; ``extend`` left out; the steps
that were done lost at a cancellation; the next request taken before the cancelled work has ended;
an end not tried again; the text of an exception in the report; the look at who acts left out while
it works; the lease extended without its yes, or before it; no answer taken as a no; the asker
looked at; ``unavailable`` left as ``stopped``; a second connection beside one that hangs."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import psycopg
import pytest

from brain.core import operator_request_loop as loop
from brain.core import operator_requests as requests
from brain.core.operator_request_policy import PERFORMERS
from brain.core.operator_request_steps_policy import Steps
from brain.core.operator_requests import Request
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.operator_request_loop_support import Rig, outcomes, until
from tests.core.operator_request_support import (
    ASKER,
    PERSON,
    TEST,
    everything,
    source,
    update,
)

pytestmark = pytest.mark.anyio

CANARY = "CANARY-TEXT"
CREDENTIALS = {"action": "credentials", "fields": ["token"]}
APPROVE = {"action": "approve", "references": ["console:token"]}
Build = Callable[..., Rig]


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


@pytest.fixture
async def conn(url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as made:
        yield made


@pytest.fixture
def build(url: str, conn: psycopg.AsyncConnection[Any]) -> Build:
    return lambda performer="worker": Rig(url, conn, performer)


@pytest.fixture(params=PERFORMERS)
def rig(request: pytest.FixtureRequest, build: Build) -> Rig:
    return build(request.param)


class Held:
    """Work that waits at a barrier, and says when it was cancelled and when it has ended."""

    def __init__(self, rig: Rig, *, cleaning: bool = False) -> None:
        self.rig = rig
        self.begun = asyncio.Event()
        self.go = asyncio.Event()
        self.cancelled_at: float | None = None
        self.cleaned = asyncio.Event()
        if not cleaning:
            self.cleaned.set()

    async def __call__(self, request: Request, ended: Steps) -> str | None:
        self.begun.set()
        try:
            await self.go.wait()
        except asyncio.CancelledError:
            self.cancelled_at = self.rig.time.now
            await self.cleaned.wait()
            raise
        for _ in request.steps:
            ended("done")
        return None


# --- what is carried out --------------------------------------------------------------------------


@pytest.mark.parametrize("confirmed", [False, True])
async def test_a_request_is_carried_out(
    rig: Rig, confirmed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def carry(request: Request, ended: Steps) -> str | None:
        assert (request.number, request.state) == (number, "running")
        ended("done", None, {"found": 3})
        return None

    rig.carry = carry
    number = await rig.add(confirmed=confirmed)
    async with rig.running():
        found = await rig.ended(number)
        await rig.idle()
    assert (found.state, found.failed_code) == ("done", None)
    assert found.result is not None
    action = found.actions[0]
    assert found.result["steps"] == [
        {"action": action, "outcome": "done", "code": None, "report": {"found": 3}}
    ]
    assert rig.asked == [PERSON if confirmed else ASKER]
    fields = [
        record.fields  # type: ignore[attr-defined]
        for record in caplog.records
        if record.message == "operator request"
    ]
    assert [each.pop("event") for each in fields] == ["started", "ended"]
    assert fields[0] == fields[1]
    assert fields[0] == {
        "number": number,
        "actions": [action],
        "source_id": found.source_id and str(found.source_id),
        "channel": "mcp",
        "performer": rig.performer,
        "code": None,
    }


async def test_one_after_the_other_the_confirmed_first_and_at_once(rig: Rig) -> None:
    """The time stands still, so each is taken directly after the one before."""
    first = await rig.add()
    second = await rig.add(confirmed=True)
    async with rig.running():
        await rig.ended(first)
        await rig.idle()
        assert rig.carried == [second, first]
        third = await rig.add()
        await asyncio.sleep(0.05)
        assert (await rig.get(third)).state == "queued"  # it rests
        rig.loop.wake()
        await rig.ended(third)
        await rig.idle()
        fourth = await rig.add()
        rig.time.go_on(30)
        await rig.ended(fourth)


async def test_two_loops_carry_a_request_out_once(rig: Rig, build: Build) -> None:
    other = build(rig.performer)
    numbers = [await rig.add() for _ in range(6)]
    async with rig.running(), other.running():
        for number in numbers:
            await rig.ended(number)
    assert sorted(rig.carried + other.carried) == numbers


# --- the look at the request (criterion 2) --------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "columns"),
    [
        ("not_confirmed", {"steps": [{"action": "rebuild_index"}]}),
        ("not_confirmed", {"steps": [{"action": "rebuild_index"}], "channel": "console"}),
        ("invalid", {"steps": [{"action": CANARY}]}),
        ("invalid", {"steps": [{"action": "check_index"}, {"no": CANARY}, {"action": 7}]}),
        ("invalid", {"steps": [{"action": "check_index", CANARY: 1}]}),
        ("invalid", {"steps": [{"action": "rebuild_index", "lock_wait_seconds": 0}]}),
        ("invalid", {"steps": [{"action": "count_purge"}]}),  # another performer's
        ("invalid", {"steps": [{"action": "reindex"}]}),  # without a source
        ("invalid", {"steps": [{"action": "x" * 70_000}]}),
    ],
)
async def test_nothing_is_done_for(
    build: Build, code: str, columns: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    rig = build()
    bad = await rig.add(**columns)
    good = await rig.add()
    async with rig.running():
        found = await rig.ended(bad)
        assert (await rig.ended(good)).state == "done"
    assert (found.state, found.failed_code) == ("failed", code)
    assert found.result is not None
    actions = [s["action"] for s in columns["steps"] if isinstance(s.get("action"), str)]
    if len(actions[0]) > 65_536:
        actions = []  # longer than a result
    assert found.result["steps"] == [
        {"action": action, "outcome": "not_started", "code": None, "report": None}
        for action in actions
    ]
    assert rig.carried == [good]
    assert CANARY not in "".join(str(vars(record)) for record in caplog.records)


async def test_a_source_that_the_action_does_not_have(build: Build) -> None:
    rig = build()
    bad = await rig.add(steps=[{"action": "check_index"}], source_id=await source(rig.conn))
    async with rig.running():
        assert (await rig.ended(bad)).failed_code == "invalid"
    assert rig.carried == []


# --- who acts (criterion 3) -----------------------------------------------------------------------


async def test_who_may_not_act_has_nothing_done(rig: Rig) -> None:
    async def nobody(name: str) -> bool:
        return False

    rig.allowed = nobody
    asked, confirmed = await rig.add(), await rig.add(confirmed=True)
    async with rig.running():
        for number in (asked, confirmed):
            found = await rig.ended(number)
            assert (found.state, found.failed_code) == ("failed", "not_allowed")
            assert [each[1:] for each in outcomes(found)] == [("not_started", None)]
    assert (rig.carried, rig.asked) == ([], [PERSON, ASKER])


async def test_the_one_who_confirmed_acts(rig: Rig) -> None:
    async def only_the_person(name: str) -> bool:
        return name == PERSON

    rig.allowed = only_the_person
    number = await rig.add(confirmed=True)
    async with rig.running():
        assert (await rig.ended(number)).state == "done"


async def test_a_look_that_fails_is_no_yes(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    async def away(name: str) -> bool:
        raise psycopg.OperationalError(CANARY)

    rig.allowed = away
    number = await rig.add()
    async with rig.running():
        found = await rig.ended(number)
    assert (found.state, found.failed_code, rig.carried) == ("failed", "unavailable", [])
    assert [each[1:] for each in outcomes(found)] == [("not_started", None)]
    assert CANARY not in "".join(str(vars(record)) for record in caplog.records)


async def test_a_look_without_an_answer_ends_after_its_time(rig: Rig) -> None:
    asked = asyncio.Event()

    async def hangs(name: str) -> bool:
        asked.set()
        await asyncio.Event().wait()
        return True

    rig.allowed = hangs
    number = await rig.add()
    async with rig.running():
        await asked.wait()
        await rig.time.asleep(60)  # the lease is kept meanwhile
        await asyncio.sleep(0.02)
        rig.time.go_on(30)
        found = await rig.ended(number)
    assert (found.failed_code, rig.carried) == ("unavailable", [])


# --- who is switched off while it works ----------------------------------------------------------


async def test_who_is_switched_off_ends_the_work(rig: Rig) -> None:
    enabled = {PERSON}  # who asked is off all the time, which stops nothing

    async def looked(name: str) -> bool:
        return name in enabled

    rig.allowed, rig.carry = looked, (held := Held(rig))
    number = await rig.add(confirmed=True)
    async with rig.running():
        await held.begun.wait()
        for _ in range(2):
            await rig.time.asleep(60)
            rig.time.go_on(60)
        await rig.time.asleep(60)
        assert held.cancelled_at is None
        enabled.clear()
        rig.time.go_on(60)
        found = await rig.ended(number)
    assert (found.state, found.failed_code) == ("failed", "not_allowed")
    assert [each[1:] for each in outcomes(found)] == [("unknown", "not_allowed")]
    assert set(rig.asked) == {PERSON}


class Looks:
    """``may_act`` that answers as ``now`` says: yes, no, or not at all."""

    def __init__(self) -> None:
        self.now = "yes"
        self.hanging = False
        self.let_go = asyncio.Event()
        self.let_go.set()

    async def __call__(self, name: str) -> bool:
        if self.now == "raises":
            raise psycopg.OperationalError(CANARY)
        if self.now == "hangs":
            self.hanging = True
            try:
                await asyncio.Event().wait()
            finally:
                self.hanging = False
                await self.let_go.wait()
        return self.now == "yes"


async def without_an_answer(rig: Rig, looks: Looks, until_: float) -> None:
    """The time goes on to ``until_``, by the steps in which the loop sleeps then."""
    while (left := until_ - rig.time.now) > 0:
        if looks.now == "hangs":
            await until(lambda: looks.hanging)  # not still connecting
            await rig.time.asleep(min(30, left))
            rig.time.go_on(30)
            if left <= 30:
                return
        await rig.time.asleep(5)
        rig.time.go_on(5)


NO_ANSWER = ["raises", "hangs"]


@pytest.mark.parametrize("how", NO_ANSWER)
async def test_without_an_answer_the_work_ends_with_the_lease(rig: Rig, how: str) -> None:
    """Five minutes after the last yes, though the lease could be extended all the time."""
    rig.allowed, rig.carry = (looks := Looks()), (held := Held(rig))
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        begin = rig.time.now
        lease = (await rig.get(number)).lease_until
        looks.now = how
        await rig.time.asleep(60)
        rig.time.go_on(60)
        await without_an_answer(rig, looks, begin + (270 if how == "hangs" else 295))
        await rig.time.asleep(begin + 300 - rig.time.now)
        assert held.cancelled_at is None
        assert (await rig.get(number)).lease_until == lease
        await without_an_answer(rig, looks, begin + 300)
        found = await rig.ended(number)
    assert held.cancelled_at == begin + 300
    assert (found.state, found.failed_code) == ("failed", "unavailable")
    assert [each[1:] for each in outcomes(found)] == [("unknown", "unavailable")]
    assert rig.most == 1


@pytest.mark.parametrize("how", NO_ANSWER)
@pytest.mark.parametrize("answer", ["yes", "no"])
async def test_an_answer_that_comes_late_counts(rig: Rig, how: str, answer: str) -> None:
    rig.allowed, rig.carry = (looks := Looks()), (held := Held(rig))
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        begin, looks.now = rig.time.now, how
        await rig.time.asleep(60)
        rig.time.go_on(60)
        await without_an_answer(rig, looks, begin + 200)
        looks.now = answer  # before the next look, which begins when this test waits
        if answer == "yes":
            for _ in range(6):  # over the end of the first lease
                await rig.time.asleep(60)
                rig.time.go_on(60)
            assert held.cancelled_at is None
            held.go.set()
        found = await rig.ended(number)
    code = None if answer == "yes" else "not_allowed"
    assert found.failed_code == code
    assert [each[1:] for each in outcomes(found)] == [("unknown" if code else "done", code)]


@pytest.mark.parametrize("how", NO_ANSWER)
async def test_a_stop_without_an_answer_is_a_stop(rig: Rig, how: str) -> None:
    rig.allowed, rig.carry = (looks := Looks()), (held := Held(rig))
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        looks.now = how
        await rig.time.asleep(60)
        rig.time.go_on(60)
        await rig.time.asleep(30 if how == "hangs" else 5)
        await until(lambda: looks.hanging == (how == "hangs"))
        rig.stop.set()
        assert (await rig.ended(number)).failed_code == "stopped"


async def test_a_look_that_lets_go_late_keeps_the_only_connection(rig: Rig) -> None:
    rig.allowed, rig.carry = (looks := Looks()), (held := Held(rig))
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        looks.now = "hangs"
        looks.let_go.clear()
        await rig.time.asleep(60)
        rig.time.go_on(60)
        await until(lambda: looks.hanging)
        # It does not hold the row meanwhile: who wants to end the request does not wait for it.
        await rig.conn.execute(
            "SELECT 1 FROM operator_requests WHERE number = %s FOR UPDATE NOWAIT", (number,)
        )
        await rig.time.asleep(30)
        rig.time.go_on(30)
        await rig.time.asleep(5)
        assert (looks.hanging, rig.open) == (False, 1)  # given up, and it has not let go
        rig.time.go_on(5)
        await rig.time.asleep(30)  # tried again
        assert rig.open == 1
        looks.now = "yes"
        looks.let_go.set()
        await rig.time.asleep(60)  # it has extended
        after = await rig.add()
        held.go.set()
        assert (await rig.ended(number)).state == "done"
        assert (await rig.ended(after)).state == "done"
    assert rig.most == 1


# --- the lease (criterion 5) ----------------------------------------------------------------------


async def test_a_take_whose_commit_is_not_answered_is_no_request(rig: Rig) -> None:
    number = await rig.add()
    rig.lose = True
    async with rig.running():
        await rig.idle()
        assert (await rig.get(number)).state == "running"
        rig.lose = False
        after = await rig.add()
        rig.time.go_on(30)
        await rig.ended(after)
        assert rig.carried == [after]
        await update(rig.conn, number, "lease_until = now() - interval '1 second'")
        rig.loop.wake()
        await rig.idle()
    assert (await rig.get(number)).state == "lost"
    assert rig.carried == [after]


async def test_a_take_without_an_answer_ends_after_its_time(rig: Rig) -> None:
    number = await rig.add()
    rig.held = asyncio.Event()
    async with rig.running():
        await until(lambda: rig.open == 1 and rig.time.sleeping(30))
        rig.time.go_on(30)
        await rig.idle()
        assert (await rig.get(number)).state == "queued"
        assert rig.carried == []
        rig.held = None
        rig.time.go_on(30)
        await rig.ended(number)


async def test_the_lease_is_extended_while_it_works(rig: Rig) -> None:
    rig.carry = held = Held(rig)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        before = (await rig.get(number)).lease_until
        for _ in range(10):  # twice the lease
            await rig.time.asleep(60)
            rig.time.go_on(60)
        await rig.time.asleep(60)
        after = (await rig.get(number)).lease_until
        assert before is not None
        assert after is not None
        assert after > before
        assert held.cancelled_at is None
        held.go.set()
        assert (await rig.ended(number)).state == "done"


async def test_a_lease_that_is_over_ends_the_work_before_the_next_is_taken(rig: Rig) -> None:
    rig.carry = held = Held(rig, cleaning=True)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        after = await rig.add()
        await update(rig.conn, number, "lease_until = now() - interval '1 second'")
        await rig.time.asleep(60)
        rig.time.go_on(60)
        await until(lambda: held.cancelled_at is not None)
        await asyncio.sleep(0.05)
        assert (await rig.get(after)).state == "queued"  # the cancelled work has not ended
        assert (await rig.get(number)).state == "lost"
        rig.carry = None
        held.cleaned.set()
        found = await rig.ended(number)
        await rig.ended(after)
    assert (found.state, found.failed_code) == ("failed", "stopped")
    assert [each[1:] for each in outcomes(found)] == [("unknown", "stopped")]
    assert rig.carried == [number, after]


async def test_a_database_that_is_away_for_longer_than_the_lease(rig: Rig) -> None:
    """The lease is counted from before the ``extend`` that said yes was sent."""
    rig.carry = held = Held(rig)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        begin = rig.time.now
        await rig.time.asleep(60)
        rig.held = asyncio.Event()
        rig.time.go_on(60)
        await until(lambda: rig.open == 1)
        rig.time.go_on(20)  # so long it waits for its answer
        rig.held.set()
        await rig.time.asleep(60)
        rig.away, rig.held = True, None
        rig.time.go_on(60)
        while rig.time.now < begin + 355:
            await rig.time.asleep(5)
            rig.time.go_on(5)
        await rig.time.asleep(5)
        assert held.cancelled_at is None
        rig.time.go_on(5)
        await until(lambda: held.cancelled_at is not None)
        assert held.cancelled_at == begin + 360
        await rig.idle()  # it could not be written
        await update(rig.conn, number, "lease_until = now() - interval '1 second'")
        rig.away, rig.carry = False, None
        after = await rig.add()
        rig.time.go_on(30)
        await rig.ended(after)
    assert (await rig.get(number)).state == "lost"


async def test_an_extend_that_hangs_does_not_outlast_the_lease(rig: Rig) -> None:
    rig.carry = held = Held(rig)
    await rig.add()
    async with rig.running():
        await held.begun.wait()
        begin = rig.time.now
        await rig.time.asleep(60)
        rig.away = True
        rig.time.go_on(60)
        await rig.time.asleep(5)
        rig.away, rig.held = False, asyncio.Event()
        rig.time.go_on(215)  # 25 seconds are left, and an extend may take 30
        await until(lambda: rig.open == 1)
        await rig.time.asleep(25)
        assert held.cancelled_at is None
        rig.time.go_on(25)
        await until(lambda: held.cancelled_at is not None)
        assert held.cancelled_at == begin + 300
        rig.held.set()


async def test_a_database_that_is_back_for_the_end_gets_it(rig: Rig) -> None:
    rig.carry = held = Held(rig, cleaning=True)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        begin, rig.away = rig.time.now, True
        await rig.time.asleep(60)
        rig.time.go_on(60)
        while rig.time.now < begin + 300:
            await rig.time.asleep(5)
            rig.time.go_on(5)
        await until(lambda: held.cancelled_at is not None)
        rig.away = False
        held.cleaned.set()
        found = await rig.ended(number)
    assert (found.state, found.failed_code) == ("failed", "unavailable")


async def test_the_first_lease_is_counted_from_before_the_take(rig: Rig) -> None:
    rig.carry = held = Held(rig)
    await rig.add()
    rig.held = asyncio.Event()
    async with rig.running():
        await until(lambda: rig.open == 1 and rig.time.sleeping(30))
        begin = rig.time.now
        rig.time.go_on(20)
        rig.held.set()
        await held.begun.wait()
        await rig.time.asleep(60)
        rig.away = True
        rig.time.go_on(60)
        while rig.time.now < begin + 295:
            await rig.time.asleep(5)
            rig.time.go_on(5)
        await rig.time.asleep(5)
        assert held.cancelled_at is None
        rig.time.go_on(5)
        await until(lambda: held.cancelled_at is not None)
        assert held.cancelled_at == begin + 300


async def test_a_database_that_is_away_for_a_moment(rig: Rig) -> None:
    rig.carry = held = Held(rig)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        await rig.time.asleep(60)
        rig.away = True
        rig.time.go_on(60)
        await rig.time.asleep(5)
        rig.away = False
        rig.time.go_on(5)
        await rig.time.asleep(60)
        held.go.set()
        assert (await rig.ended(number)).state == "done"


async def test_a_killed_process_leaves_a_lost_request(rig: Rig, url: str) -> None:
    """The child of ``operator_request_loop_child`` is killed while it carries the request out."""
    number = await rig.add()
    child = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "tests.core.operator_request_loop_child", rig.performer),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert child.stdin is not None
    assert child.stdout is not None
    try:
        child.stdin.write(f"{url}\n".encode())
        await child.stdin.drain()
        line = await asyncio.wait_for(child.stdout.readline(), 30)
        assert line == f"{number}\n".encode()
    finally:
        child.kill()
        await child.wait()
    assert (await rig.get(number)).state == "running"
    await update(rig.conn, number, "lease_until = now() - interval '1 second'")
    async with rig.running():
        await rig.idle()
        after = await rig.add()
        rig.loop.wake()
        await rig.ended(after)
    assert (await rig.get(number)).state == "lost"
    assert rig.carried == [after]


# --- how it ends ----------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["stop", "lease", "person", "error", "database", "code"])
async def test_the_steps_that_were_done_are_in_the_result(
    build: Build, how: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    rig = build("console")
    at_work = asyncio.Event()

    async def carry(request: Request, ended: Steps) -> str | None:
        ended("done", None, {"stored": 1})
        at_work.set()
        if how == "error":
            raise RuntimeError(CANARY)
        if how == "database":
            raise psycopg.OperationalError(CANARY)
        if how == "code":
            ended("failed", "changed", {"seen": 2})
            return "changed"
        await asyncio.Event().wait()
        return None

    async def looked(name: str) -> bool:
        return how != "person" or not at_work.is_set()

    rig.carry, rig.allowed = carry, looked
    number = await rig.add(
        confirmed=True, steps=[CREDENTIALS, APPROVE, TEST], source_id=await source(rig.conn)
    )
    async with rig.running():
        await at_work.wait()
        if how == "stop":
            rig.stop.set()
        if how == "lease":
            await update(rig.conn, number, "lease_until = now() - interval '1 second'")
        if how in ("lease", "person"):
            await rig.time.asleep(60)
            rig.time.go_on(60)
        found = await rig.ended(number)
    second = {
        "stop": ("unknown", "stopped", None),
        "lease": ("unknown", "stopped", None),
        "person": ("unknown", "not_allowed", None),
        "error": ("unknown", "error", {"error_class": "RuntimeError"}),
        "database": ("unknown", "unavailable", None),
        "code": ("failed", "changed", {"seen": 2}),
    }[how]
    assert found.failed_code == second[1]
    assert found.result is not None
    assert found.result["steps"] == [
        {"action": "credentials", "outcome": "done", "code": None, "report": {"stored": 1}},
        {"action": "approve", "outcome": second[0], "code": second[1], "report": second[2]},
        {"action": "test", "outcome": "not_started", "code": None, "report": None},
    ]
    assert CANARY not in "".join(str(vars(record)) for record in caplog.records)
    assert CANARY not in str(await everything(rig.conn))


@pytest.mark.parametrize(
    ("told", "code", "outcome", "report"),
    [
        ([], None, "unknown", {"error_class": "OperatorRequestError"}),
        ([("failed", "busy")], None, "failed", None),
        ([("done", None), ("done", None)], None, "done", None),
        ([("not_started", None)], None, "unknown", {"error_class": "OperatorRequestError"}),
        ([], "No Code", "unknown", {"error_class": "OperatorRequestError"}),
        ([("done", None, {"long": "x" * 65_536})], None, "done", None),
        ([("done", None, {"nothing": "\0"})], None, "done", None),
        ([("done", None, {"number": float("nan")})], None, "done", None),
        ([("failed", "busy", {"long": "x" * 65_536})], "busy", "failed", None),
    ],
)
async def test_a_mistake_of_the_action_is_an_error(
    build: Build, told: list[Any], code: str | None, outcome: str, report: object
) -> None:
    rig = build()

    async def carry(request: Request, ended: Steps) -> str | None:
        for each in told:
            ended(*each)
        return code

    rig.carry = carry
    number = await rig.add()
    async with rig.running():
        found = await rig.ended(number)
    assert (found.state, found.failed_code) == ("failed", "error")
    assert found.result is not None
    (step,) = found.result["steps"]
    assert (step["outcome"], step["report"]) == (outcome, report)


async def test_an_end_that_cannot_be_written_at_first_is_written_later(rig: Rig) -> None:
    rig.carry = held = Held(rig)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        await rig.time.asleep(60)
        rig.away = True
        held.go.set()
        for _ in range(3):
            await rig.time.asleep(5)
            assert (await rig.get(number)).state == "running"
            rig.time.go_on(5)
        await rig.time.asleep(5)
        rig.away = False
        rig.time.go_on(5)
        found = await rig.ended(number)
    assert (found.state, rig.carried) == ("done", [number])


async def test_an_end_whose_commit_is_not_answered_is_written_once(rig: Rig) -> None:
    rig.carry = held = Held(rig)
    number = await rig.add()
    async with rig.running():
        await held.begun.wait()
        await rig.time.asleep(60)
        rig.lose = True
        held.go.set()
        await rig.time.asleep(5)
        written = await rig.get(number)
        rig.lose = False
        rig.time.go_on(5)
        await rig.idle()
    assert written.state == "done"
    assert await rig.get(number) == written


async def test_a_stop_while_the_request_is_taken(rig: Rig) -> None:
    number = await rig.add()
    rig.held = asyncio.Event()
    async with rig.running() as task:
        await until(lambda: rig.open == 1)
        rig.stop.set()
        rig.held.set()
        found = await rig.ended(number)
        await asyncio.wait_for(task, 30)
    assert (found.failed_code, rig.carried) == ("stopped", [])
    assert [each[1:] for each in outcomes(found)] == [("not_started", None)]


async def test_a_stop_takes_nothing_more(rig: Rig) -> None:
    async with rig.running() as task:
        await rig.idle()
        number = await rig.add()
        rig.stop.set()
        await asyncio.wait_for(task, 30)
    assert (await rig.get(number)).state == "queued"


async def test_work_that_ended_well_at_its_cancellation_is_done(rig: Rig) -> None:
    begun = asyncio.Event()

    async def carry(request: Request, ended: Steps) -> str | None:
        begun.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ended("done")
        return None

    rig.carry = carry
    number = await rig.add()
    async with rig.running():
        await begun.wait()
        rig.stop.set()
        assert (await rig.ended(number)).state == "done"


async def test_an_error_does_not_end_the_loop(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    rig.away = True
    async with rig.running():
        await rig.idle()
        number = await rig.add()
        opened = rig.opened
        await asyncio.sleep(0.05)
        assert rig.opened == opened  # it rests first
        rig.away = False
        rig.time.go_on(30)
        await rig.ended(number)
    texts = "".join(str(vars(record)) for record in caplog.records)
    assert "OperationalError" in texts
    assert "CANARY-AWAY" not in texts


def test_the_lease_here_is_that_of_the_database() -> None:
    assert f"interval '{loop.LEASE_SECONDS / 60:.0f} minutes'" in requests._LEASE
