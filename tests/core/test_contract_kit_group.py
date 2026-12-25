"""The kit rule ``evidence-together`` (``docs/work/M12-72.md`` decision 9, criterion 10): the fake
with ``permissions_of`` passes, and every connector that mixes its answers up, or that hides a limit
in them, fails. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    EvidenceAnswer,
    EvidenceBatch,
    ItemRef,
    RateLimited,
    Source,
)
from brain.testing.connector_contract import (
    ContractFailure,
    ContractReport,
    LimitSwitch,
    Step,
    run_contract,
)
from brain.testing.fake_connector import FakeBackend, FakeConnector, GroupedFakeConnector
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-KIT"
Refs = tuple[ItemRef, ...]


async def run(cls: type[FakeConnector], **changes: Any) -> ContractReport:
    backend = FakeBackend()
    scenario = replace(standard_scenario(backend), **changes)
    return await run_contract(lambda: cls(backend, page_size=2), scenario)


async def fails(cls: type[FakeConnector], match: str, rule: str = "evidence-together") -> None:
    with pytest.raises(ContractFailure) as info:
        await run(cls)
    assert info.value.rule == rule, str(info.value)
    assert match in str(info.value)
    assert CANARY not in str(info.value)
    assert info.value.__context__ is None


async def test_the_fake_with_the_call_passes_and_one_without_it_as_before() -> None:
    with_call, without = await run(GroupedFakeConnector), await run(FakeConnector)
    assert with_call.together > 100
    assert replace(with_call, together=0) == without
    assert without.together == 0


def editing(edit: Callable[[list[EvidenceAnswer], Refs], Any]) -> type[FakeConnector]:
    """The fake whose batch is ``edit(answers, refs)``, with the batch's limit."""

    class Editing(GroupedFakeConnector):
        async def permissions_of(self, source: Source, refs: Refs) -> Any:
            found = await super().permissions_of(source, refs)
            edited = edit(list(found.answers), refs)
            return EvidenceBatch(edited, found.limit) if type(edited) is list else edited

    return Editing


def swapped(answers: list[EvidenceAnswer], refs: Refs) -> list[EvidenceAnswer]:
    """``a`` and ``d`` have each other's evidence."""
    held = {a.external_id: a for a in answers}
    if not {"a", "d"} <= set(held):
        return answers
    other = {"a": held["d"], "d": held["a"]}
    return [replace(other.get(a.external_id, a), external_id=a.external_id) for a in answers]


def one_for_all(answers: list[EvidenceAnswer], refs: Refs) -> list[EvidenceAnswer]:
    evidence = next(a.evidence for a in answers if a.evidence is not None)
    return [EvidenceAnswer(a.external_id, evidence) for a in answers]


def by_place(answers: list[EvidenceAnswer], refs: Refs) -> list[EvidenceAnswer]:
    """Right when asked in the order of the ids, and only then."""
    ids = sorted(ref.external_id for ref in refs)
    return [replace(a, external_id=i) for a, i in zip(answers, ids, strict=True)]


def deleted_shown(answers: list[EvidenceAnswer], refs: Refs) -> list[EvidenceAnswer]:
    evidence = next(a.evidence for a in answers if a.evidence is not None)
    return [EvidenceAnswer(a.external_id, evidence) if a.outcome == "gone" else a for a in answers]


def unknown_ends_it(answers: list[EvidenceAnswer], refs: Refs) -> list[EvidenceAnswer]:
    """After an item with unknown evidence every other is ``unknown`` too."""
    place = next((n for n, a in enumerate(answers) if a.outcome == "unknown"), len(answers))
    rest = [EvidenceAnswer(a.external_id, outcome="unknown") for a in answers[place:]]
    return answers[:place] + rest


def spoofed(answers: list[EvidenceAnswer], refs: Refs) -> list[EvidenceAnswer]:
    evidence = next(a.evidence for a in answers if a.evidence is not None)
    object.__setattr__(evidence, "read_at", evidence.read_at.replace(tzinfo=None))
    return answers


@pytest.mark.parametrize(
    ("edit", "match"),
    [
        (swapped, "'a' has another answer than by itself"),
        (one_for_all, "has another answer than by itself"),
        (by_place, "has another answer than by itself"),
        (deleted_shown, "'d' has another answer than by itself"),
        (unknown_ends_it, "has another answer than by itself"),
        (lambda answers, refs: answers[:-1], "has no answer"),
        (lambda answers, refs: [*answers, answers[0]], "has two answers"),
        (
            lambda answers, refs: [*answers, EvidenceAnswer(CANARY, outcome="unknown")],
            "names an item that was not asked for",
        ),
        (lambda answers, refs: EvidenceBatch(answers, RateLimited(1)), "a limit that is not there"),
        (lambda answers, refs: tuple(answers), "gave no EvidenceBatch"),
    ],
    ids=[
        "two swapped",
        "one evidence for all",
        "by the place",
        "a deleted item with evidence",
        "an unknown item changes others",
        "one left out",
        "one twice",
        "one not asked for",
        "a limit that is not there",
        "no batch",
    ],
)
async def test_a_connector_that_mixes_its_answers_up_fails(edit: Any, match: str) -> None:
    await fails(editing(edit), match)


async def test_the_times_are_checked() -> None:
    await fails(editing(spoofed), "read_at is naive", "evidence-read-at")


async def test_an_error_of_the_call_fails() -> None:
    class Broken(GroupedFakeConnector):
        async def permissions_of(self, source: Source, refs: Refs) -> EvidenceBatch:
            raise ConnectorError(CANARY)

    await fails(Broken, "permissions_of raised an exception")


# --- with the limit on ----------------------------------------------------------------------------


def at_the_limit(give: Callable[[Refs, RateLimited], Any]) -> type[FakeConnector]:
    """The fake that gives ``give(refs, limit)`` in place of a bare limit."""

    class Hiding(GroupedFakeConnector):
        async def permissions_of(self, source: Source, refs: Refs) -> Any:
            try:
                return await super().permissions_of(source, refs)
            except RateLimited as error:
                limit = error
            return give(refs, limit)

    return Hiding


def raise_other(refs: Refs, limit: RateLimited) -> None:
    raise ConnectorError(CANARY)


def unknown(refs: Refs) -> list[EvidenceAnswer]:
    return [EvidenceAnswer(ref.external_id, outcome="unknown") for ref in refs]


@pytest.mark.parametrize(
    ("give", "match"),
    [
        (lambda refs, limit: EvidenceBatch(unknown(refs)), "a batch without the limit"),
        (lambda refs, limit: EvidenceBatch(unknown(refs), limit), "has another answer"),
        (lambda refs, limit: EvidenceBatch([], limit), "a limit without an answer"),
        (lambda refs, limit: None, "gave no EvidenceBatch"),
        (raise_other, "raised an exception other than RateLimited"),
    ],
    ids=["unknown without the limit", "unknown beside the limit", "no answer", "none", "other"],
)
async def test_a_connector_that_hides_the_limit_fails(give: Any, match: str) -> None:
    await fails(at_the_limit(give), match)


async def test_a_limit_kept_after_it_ended_fails() -> None:
    class Keeping(GroupedFakeConnector):
        met: RateLimited | None = None

        async def permissions_of(self, source: Source, refs: Refs) -> EvidenceBatch:
            if self.met is not None:
                raise self.met
            try:
                return await super().permissions_of(source, refs)
            except RateLimited as error:
                self.met = error
                raise

    await fails(Keeping, "permissions_of raised an exception")


class Budgeted(GroupedFakeConnector):
    """While the source is limited, ``permissions_of`` still reads three items."""

    wrong = False

    async def permissions_of(self, source: Source, refs: Refs) -> EvidenceBatch:
        if not self.backend.limited:
            return await super().permissions_of(source, refs)
        self.backend.unlimit()
        try:
            found = await super().permissions_of(source, refs[:3])
        finally:
            self.backend.limit(60)
        answers = list(found.answers)
        if self.wrong:
            answers = one_for_all([a for a in answers if a.evidence is not None] + answers, refs)
            answers = answers[-3:]
        return EvidenceBatch(answers, RateLimited(60))


class WronglyBudgeted(Budgeted):
    wrong = True


async def test_answers_beside_the_limit_are_those_of_before_it() -> None:
    assert (await run(Budgeted)).together == (await run(GroupedFakeConnector)).together + 3
    await fails(WronglyBudgeted, "has another answer than by itself")


# --- the scenario ---------------------------------------------------------------------------------


@pytest.mark.parametrize("lacks", ["different principals", "an item without evidence"])
async def test_a_scenario_that_could_not_tell_fails(lacks: str) -> None:
    groups = ["fake:group/r", "fake:group/r" if lacks == "different principals" else "fake:group/s"]
    unknown_items = frozenset({"b"} if lacks == "different principals" else ())

    async def check(cls: type[FakeConnector]) -> None:
        backend = FakeBackend()

        def adds() -> None:
            for item, group in zip("ab", groups, strict=True):
                backend.add(item, f"docs/{item}.md", item.encode(), principals=[group])
            backend.unknown |= unknown_items

        step = Step("adds", adds, expect={"a": "added", "b": "added"}, unknown=unknown_items)
        scenario = replace(standard_scenario(backend), steps=[step], rate_limit=None)
        await run_contract(lambda: cls(backend), scenario)

    await check(FakeConnector)  # without the call: as before
    with pytest.raises(ContractFailure) as info:
        await check(GroupedFakeConnector)
    assert info.value.rule == "scenario"


async def test_the_switch_is_turned_off_when_the_rule_fails() -> None:
    backend = FakeBackend()
    scenario = standard_scenario(backend)
    seen: list[str] = []

    def on() -> None:
        seen.append("on")
        backend.limit(60)

    def off() -> None:
        seen.append("off")
        backend.unlimit()

    hiding = at_the_limit(lambda refs, limit: EvidenceBatch(unknown(refs)))
    with pytest.raises(ContractFailure):
        await run_contract(
            lambda: hiding(backend), replace(scenario, rate_limit=LimitSwitch(on, off))
        )
    assert seen == ["on", "off", "on", "off"]
