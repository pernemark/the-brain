"""Checking a batch of evidence gives the event loop its turns, keeps little, and lets nothing past
a rule (``docs/work/M12-72.md`` decision 8, criterion 11).

Reading an answer costs a fixed time (``ReadKey`` of ``listing_support``): nothing here depends on
how fast the machine is. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from brain.core.connector_api import (
    EvidenceAnswer,
    EvidenceBatch,
    PermissionEvidence,
    Principal,
    RateLimited,
)
from brain.core.connector_evidence_check import CheckedAnswer, CheckedEvidence
from tests.core.group_support import altered, answer, asked, group_of, read_at
from tests.core.listing_support import TURN, Clock, ReadKey, beside, clock

__all__ = ["clock"]  # the fixture

pytestmark = pytest.mark.anyio

COST = 0.03  # of reading one answer by the test's clock: a turn is due after every second one
UNKNOWN = CheckedAnswer("unknown")
ERROR = CheckedAnswer("error")
CANARY = "LEAK-CANARY-TURN"


def on_read(given: EvidenceAnswer, read: Callable[[], None]) -> None:
    """``read`` is called when the core reads the id of ``given``, once."""
    own = vars(given)
    key = ReadKey("external_id")
    key.on_read = None
    own[key] = own.pop("external_id")
    key.on_read = read


def logged(given: Sequence[EvidenceAnswer], log: list[str], clock: Clock, seconds: float) -> None:
    def reader(name: str) -> Callable[[], None]:
        def read() -> None:
            log.append(name)
            clock.add(seconds)

        return read

    for number, one in enumerate(given):
        on_read(one, reader(f"i{number}"))


def true(number: int) -> CheckedAnswer:
    return CheckedAnswer("known", (group_of(number),), read_at(number))


async def test_at_most_eight_answers_are_checked_between_two_turns() -> None:
    """Each check really takes 10 ms. Mutations: no turn; a turn after every 50 answers."""
    given = [answer(n) for n in range(100)]
    since = [0]

    def cost() -> None:
        time.sleep(0.01)
        since[0] += 1

    for one in given:
        on_read(one, cost)
    pieces: list[int] = []

    def step() -> None:
        pieces.append(since[0])
        since[0] = 0

    async with beside(step):
        found = await asked(EvidenceBatch(given), 100)
        pieces.append(since[0])
    assert len(found.answers) == 100
    assert sum(pieces) == 100
    assert max(pieces) <= 8


async def test_without_time_there_is_no_turn(clock: Clock) -> None:
    turns: list[None] = []
    given = EvidenceBatch([answer(n) for n in range(250)])
    async with beside(lambda: turns.append(None)):
        before = len(turns)
        await asked(given, 250)
        assert len(turns) == before


async def test_two_checks_at_once_do_not_go_on_by_single_answers(clock: Clock) -> None:
    """What others do in a turn is no work of this check. Mutation: the clock read before the
    turn."""
    logs: list[list[str]] = [[], []]
    batches = []
    for log in logs:
        given = [answer(n) for n in range(200)]
        logged(given, log, clock, 0.001)
        batches.append(EvidenceBatch(given))

    def step() -> None:
        clock.add(0.060)
        for log in logs:
            log.append(TURN)

    async with beside(step):
        await asyncio.gather(*(asked(one, 200) for one in batches))
    for log in logs:
        pieces = [len(piece.split()) for piece in " ".join(log).split(TURN)]
        assert sum(pieces) == 200
        assert len([p for p in pieces if p]) <= 6


# --- cancelled and closed -------------------------------------------------------------------------


async def test_cancelled_in_a_turn_it_ends_with_the_cancellation(clock: Clock) -> None:
    log: list[str] = []
    given = [answer(n) for n in range(20)]
    logged(given, log, clock, COST)
    main: asyncio.Task[Any]

    async def stop() -> None:
        main.cancel()
        log.append("cancelled")

    main = asyncio.create_task(asked(EvidenceBatch(given), 20, stop))
    with pytest.raises(asyncio.CancelledError):
        await main
    assert main.cancelled()
    for _ in range(20):  # nothing goes on without the task
        await asyncio.sleep(0)
    assert log == ["i0", "i1", "cancelled"]


def test_closed_in_a_turn_it_ends_quietly(clock: Clock) -> None:
    """Driven by hand, without a loop. Mutation: the turn inside the guard, which makes a
    violation of the ``GeneratorExit``."""
    log: list[str] = []
    given = [answer(n) for n in range(20)]
    logged(given, log, clock, COST)
    work = asked(EvidenceBatch(given), 20)
    work.send(None)
    assert log == ["i0", "i1"]
    work.close()
    assert log == ["i0", "i1"]


# --- altered in a turn ----------------------------------------------------------------------------


class Altered:
    """Six answers in a list of the connector's own, and one alteration made in the first turn, by
    a task of its own: ``i0`` and ``i1`` are read, the rest is not."""

    def __init__(self, clock: Clock) -> None:
        self.log: list[str] = []
        self.answers = [answer(n) for n in range(6)]
        self.batch = EvidenceBatch(self.answers)
        object.__setattr__(self.batch, "answers", self.answers)
        logged(self.answers, self.log, clock, COST)

    async def check(self, alter: Callable[[], object]) -> CheckedEvidence:
        async def in_the_turn() -> None:
            alter()
            self.log.append("altered")

        step: Callable[[], Awaitable[None]] = in_the_turn
        found = await asked(self.batch, 6, step)
        assert self.log == ["i0", "i1", "altered", "i2", "i3", "i4", "i5"]
        return found


TRUTH = {f"i{n}": true(n) for n in range(6)}


def forbidden() -> PermissionEvidence:
    evidence = PermissionEvidence([group_of(4)], read_at(4))
    object.__setattr__(evidence, "principals", frozenset({Principal("user:id/u1")}))
    return evidence


ALTERATIONS: dict[str, tuple[Callable[[Altered], object], dict[str, CheckedAnswer]]] = {
    "an unread answer breaks a rule": (
        lambda a: altered(a.answers[4], evidence=forbidden()),
        {"i4": ERROR},
    ),
    "an unread answer gets another valid group": (
        lambda a: altered(a.answers[4], evidence=PermissionEvidence([group_of(9)], read_at(9))),
        {"i4": true(9)},
    ),
    "a read answer is changed": (
        lambda a: altered(a.answers[1], evidence=forbidden(), outcome="gone"),
        {},
    ),
    "the evidence of a read answer is changed": (
        lambda a: object.__setattr__(
            a.answers[1].evidence, "principals", frozenset({Principal(group_of(9))})
        ),
        {},
    ),
    "more answers": (lambda a: a.answers.append(answer(0)), {}),
    "fewer answers": (lambda a: a.answers.clear(), {}),
    "other answers": (lambda a: a.answers.__setitem__(5, answer(0)), {}),
    "another tuple": (lambda a: object.__setattr__(a.batch, "answers", ()), {}),
    "a limit": (lambda a: object.__setattr__(a.batch, "limit", RateLimited(5)), {}),
    "a limit of another type": (lambda a: object.__setattr__(a.batch, "limit", CANARY), {}),
}


@pytest.mark.parametrize("what", ALTERATIONS)
async def test_altered_in_a_turn_nothing_gets_past_a_rule(clock: Clock, what: str) -> None:
    alter, differs = ALTERATIONS[what]
    given = Altered(clock)
    found = await given.check(lambda: alter(given))
    assert found == CheckedEvidence(TRUTH | differs, None)


async def test_an_unread_answer_that_takes_the_id_of_a_read_one(clock: Clock) -> None:
    """Both are ``unknown``: the one answered twice, and the one without an answer."""
    given = Altered(clock)

    def alter() -> None:
        own = vars(given.answers[4])
        [key] = [name for name in own if type(name) is ReadKey]
        own[key] = "i0"

    found = await given.check(alter)
    assert found.answers == TRUTH | {"i0": UNKNOWN, "i4": UNKNOWN}


# --- what the check keeps -------------------------------------------------------------------------

MEASURE = """
import asyncio, json, tracemalloc
from brain.core.connector_api import EvidenceAnswer, EvidenceBatch, PermissionEvidence
from tests.core.group_support import asked, read_at

def one(n):
    evidence = PermissionEvidence([f"fake:u/{p}" for p in range(1800)], read_at(n))
    return EvidenceAnswer(f"i{n}", evidence)

asyncio.run(asked(EvidenceBatch([one(0)]), 1))  # what is loaded or made once
tracemalloc.start()
some = [one(n) for n in range(5)]
batch = tracemalloc.get_traced_memory()[0] * 50
tracemalloc.stop()
given = EvidenceBatch(some + [one(n) for n in range(5, 250)])
tracemalloc.start()
found = asyncio.run(asked(given, 250))
now, peak = tracemalloc.get_traced_memory()
assert sum(len(a.principals) for a in found.answers.values()) == 250 * 1800
print(json.dumps({"batch": batch, "now": now, "peak": peak}))
"""


def test_the_check_keeps_strings_and_never_the_built_evidence() -> None:
    """250 answers of 1,800 principals, in a fresh interpreter. Mutation: the built objects
    kept."""
    done = subprocess.run(
        [sys.executable, "-c", MEASURE],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
        timeout=600,
    )
    found = json.loads(done.stdout)
    assert found["batch"] > 100 * 2**20  # or there is nothing to compare with
    assert found["peak"] <= found["batch"] / 4, found
