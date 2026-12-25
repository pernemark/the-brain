"""The answers of ``permissions_of`` through the core's check (``docs/work/M12-72.md`` decisions 1
to 4 and 6; criteria 3, 4, 8 and 10 without a database). ``test_reconcile_groups.py`` has the
engine, ``test_evidence_turns.py`` the turns. Synthetic data only. The mutation a test turns red on
is in its docstring.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    ContractViolation,
    EvidenceAnswer,
    EvidenceBatch,
    FetchedItem,
    InvalidValue,
    ItemRef,
    PermissionEvidence,
    Principal,
    RateLimited,
    RegistryError,
    Source,
)
from brain.core.connector_evidence_check import CheckedAnswer, CheckedEvidence
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from tests.core.group_support import (
    NAMESPACES,
    Answering,
    altered,
    answer,
    asked,
    batch,
    group_of,
    read_at,
    refs,
)

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-GROUP"
UNKNOWN = CheckedAnswer("unknown")
ERROR = CheckedAnswer("error")


def true(number: int) -> CheckedAnswer:
    return CheckedAnswer("known", (group_of(number),), read_at(number))


def truth(count: int) -> dict[str, CheckedAnswer]:
    return {f"i{n}": true(n) for n in range(count)}


# --- the values -----------------------------------------------------------------------------------


def test_an_answer_holds_evidence_or_an_outcome() -> None:
    evidence = PermissionEvidence([group_of(1)], read_at(1))
    assert EvidenceAnswer("a", evidence).evidence is evidence
    for outcome in ("unknown", "gone", "failed"):
        assert EvidenceAnswer("a", outcome=outcome).outcome == outcome
    for bad in (
        lambda: EvidenceAnswer("a"),
        lambda: EvidenceAnswer("a", evidence, "unknown"),
        lambda: EvidenceAnswer("a", outcome="public"),
        lambda: EvidenceAnswer(" ", evidence),
        lambda: EvidenceAnswer("a", "public"),  # type: ignore[arg-type]
        lambda: EvidenceBatch("ab"),  # type: ignore[arg-type]
        lambda: EvidenceBatch([evidence]),  # type: ignore[list-item]
        lambda: EvidenceBatch([], ConnectorError("x")),  # type: ignore[arg-type]
    ):
        with pytest.raises(InvalidValue):
            bad()
    assert group_of(1) not in repr(EvidenceAnswer("a", evidence))


# --- criterion 3: bound to its id -----------------------------------------------------------------


async def test_answers_in_any_order_belong_to_the_ids_they_name() -> None:
    """Mutation: the answer taken by its place."""
    turned = [answer(n) for n in (3, 0, 4, 1, 2)]
    found = await asked(EvidenceBatch(turned), 5)
    assert found == CheckedEvidence(truth(5), None)


@pytest.mark.parametrize("missing", [0, 2, 4])
async def test_a_missing_id_is_unknown(missing: int) -> None:
    """Mutation: a missing id takes the evidence of the one before it."""
    found = await asked(EvidenceBatch([answer(n) for n in range(5) if n != missing]), 5)
    assert found.answers == truth(5) | {f"i{missing}": UNKNOWN}


@pytest.mark.parametrize("second", ["equal", "other principals", "an outcome", "broken", "third"])
@pytest.mark.parametrize("place", [0, 2, 5])
async def test_an_id_answered_twice_is_unknown(second: str, place: int) -> None:
    """Mutations: the first of two taken; the last of two taken."""
    again = {
        "equal": lambda: [answer(2)],
        "other principals": lambda: [answer(2, principals=frozenset({Principal(group_of(4))}))],
        "an outcome": lambda: [EvidenceAnswer("i2", outcome="failed")],
        "broken": lambda: [answer(2, principals=5)],
        "third": lambda: [answer(2), answer(2)],
    }[second]()
    given = [answer(n) for n in range(5)]
    given[place:place] = again
    found = await asked(EvidenceBatch(given), 5)
    assert found.answers == truth(5) | {"i2": UNKNOWN}


async def test_an_answer_for_an_id_not_asked_for_is_dropped_and_only_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Mutation: an id that was not asked for handed on."""
    strangers = [
        EvidenceAnswer(f"{CANARY}-{n}", PermissionEvidence([f"fake:group/{CANARY}"], read_at(1)))
        for n in range(3)
    ]
    with caplog.at_level(logging.DEBUG):
        found = await asked(EvidenceBatch([strangers[0], answer(0), *strangers[1:], answer(1)]), 2)
    assert found.answers == truth(2)
    assert found.not_asked == 3
    [record] = [r for r in caplog.records if r.name.startswith("brain")]
    assert vars(record)["fields"]["count"] == 3
    assert set(vars(record)["fields"]) == {"source_id", "count"}
    assert not any(CANARY in repr(vars(r)) for r in caplog.records)


# --- criterion 4: each by itself ------------------------------------------------------------------


class SubclassedEvidence(PermissionEvidence):
    """Evidence of a class of the connector's own."""


class Boom(BaseException):
    """A ``BaseException`` of the connector's own."""


class RaisingKey(str):
    __slots__ = ("error",)
    error: BaseException
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        raise self.error


def raising(error: BaseException) -> Callable[[EvidenceAnswer], object]:
    """Reading the principals raises ``error``."""

    def alter(given: EvidenceAnswer) -> None:
        own = vars(given.evidence)
        key = RaisingKey("principals")
        key.error = error
        own[key] = own.pop("principals")

    return alter


def with_evidence(name: str, value: object) -> Callable[[EvidenceAnswer], object]:
    return lambda given: object.__setattr__(given.evidence, name, value)


def spoofed(value: str) -> Principal:
    """A principal altered after its checks."""
    made = Principal(group_of(1))
    object.__setattr__(made, "value", value)
    return made


BROKEN: dict[str, Callable[[EvidenceAnswer], object]] = {
    "a foreign namespace": with_evidence("principals", frozenset({Principal(f"web:g/{CANARY}")})),
    "a reserved namespace": with_evidence("principals", frozenset({Principal("user:id/u1")})),
    "a principal over the limit": with_evidence(
        "principals", frozenset({spoofed("fake:group/" + "x" * 257)})
    ),
    "no principal": with_evidence("principals", frozenset({spoofed(CANARY)})),
    "a time without a zone": with_evidence("read_at", datetime(2026, 6, 1)),
    "a time to come": with_evidence("read_at", datetime.now(UTC) + timedelta(days=1)),
    "a subclass of the evidence": lambda given: altered(
        given, evidence=SubclassedEvidence([group_of(1)], read_at(1))
    ),
    "a bare string": lambda given: altered(given, evidence="public"),
    "both": lambda given: altered(given, outcome="unknown"),
    "both, with an outcome of another type": lambda given: altered(given, outcome=0),
    "neither": lambda given: altered(given, evidence=None),
    "an outcome nobody knows": lambda given: altered(given, evidence=None, outcome=CANARY),
    "no evidence field": lambda given: object.__delattr__(given, "evidence"),
    "no outcome field": lambda given: object.__delattr__(given, "outcome"),
    "a time deleted": lambda given: object.__delattr__(given.evidence, "read_at"),
    "raises an Exception": raising(RuntimeError(CANARY)),
    "raises its own BaseException": raising(Boom(CANARY)),
    "raises GeneratorExit": raising(GeneratorExit(CANARY)),
    "raises StopIteration": raising(StopIteration(CANARY)),
    "failed": lambda given: altered(given, evidence=None, outcome="failed"),
    "gone": lambda given: altered(given, evidence=None, outcome="gone"),
}
COUNT = 250


@pytest.mark.parametrize("place", [0, 125, 249], ids=["first", "middle", "last"])
@pytest.mark.parametrize("breaks", BROKEN.values(), ids=BROKEN.keys())
async def test_what_is_wrong_with_one_answer_is_an_error_of_that_item_alone(
    breaks: Callable[[EvidenceAnswer], object], place: int
) -> None:
    """Every other item has its own principals and its own time, all different. Mutations: the
    namespaces checked for the first answer only; one ``read_at`` for all; one item's error given
    to all."""
    given = [answer(n) for n in range(COUNT)]
    breaks(given[place])
    found = await asked(EvidenceBatch(given), COUNT)
    assert found.answers == truth(COUNT) | {f"i{place}": ERROR}
    assert CANARY not in repr(found)


async def test_an_unknown_answer_is_unknown_and_an_empty_one_is_known_with_nobody() -> None:
    given = [EvidenceAnswer("i0", outcome="unknown"), answer(1, principals=frozenset()), answer(2)]
    found = await asked(EvidenceBatch(given), 3)
    assert found.answers == {
        "i0": UNKNOWN,
        "i1": CheckedAnswer("known", (), read_at(1)),
        "i2": true(2),
    }


@pytest.mark.parametrize("make", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_an_exit_or_a_cancellation_in_an_answer_passes(make: type[BaseException]) -> None:
    given = [answer(0), answer(1)]
    raising(make())(given[1])
    work = asked(EvidenceBatch(given), 2)
    with pytest.raises(make):
        work.send(None)


# --- a call that has failed as a whole ------------------------------------------------------------


class Batch(EvidenceBatch):
    """A subclass: another type."""


class Answer(EvidenceAnswer):
    """A subclass: another type."""


class Name(str):
    """A subclass of ``str``."""

    __slots__ = ()


WHOLE: dict[str, Callable[[], object]] = {
    "none": lambda: None,
    "a list of answers": lambda: [answer(0), answer(1)],
    "a mapping": lambda: {"i0": answer(0).evidence},
    "a subclass of the batch": lambda: Batch([answer(0), answer(1)]),
    "an answer of another type": lambda: batch([answer(0), answer(1).evidence]),
    "a subclass of an answer": lambda: batch([answer(0), Answer("i1", outcome="unknown")]),
    "an id that is no string": lambda: batch([answer(0), altered(answer(1), external_id=1)]),
    "an id of a subclass of str": lambda: batch(
        [answer(0), altered(answer(1), external_id=Name("i1"))]
    ),
    "an id deleted": lambda: batch([answer(0), _without_id(answer(1))]),
    "answers that are no sequence": lambda: altered_batch("answers", {answer(0): 1}),
    "a limit of another type": lambda: altered_batch("limit", ConnectorError(CANARY)),
    "a limit that is a number": lambda: altered_batch("limit", 60),
    "answers deleted": lambda: altered_batch("answers", None, delete=True),
}


def _without_id(given: EvidenceAnswer) -> EvidenceAnswer:
    object.__delattr__(given, "external_id")
    return given


def altered_batch(name: str, value: object, *, delete: bool = False) -> EvidenceBatch:
    made = EvidenceBatch([answer(0), answer(1)])
    if delete:
        object.__delattr__(made, name)
    else:
        object.__setattr__(made, name, value)
    return made


@pytest.mark.parametrize("make", WHOLE.values(), ids=WHOLE.keys())
async def test_a_batch_that_cannot_be_read_fails_the_call(make: Callable[[], object]) -> None:
    with pytest.raises(ContractViolation) as info:
        await asked(make(), 2)
    assert type(info.value) is ContractViolation
    assert info.value.__cause__ is None
    assert info.value.__context__ is None
    assert CANARY not in str(info.value)


# --- criterion 8: bounds --------------------------------------------------------------------------


async def test_the_bound_counts_every_answer_before_one_is_read() -> None:
    """252 answers for two items, all with one id, make that one ``unknown``; 253 fail the call.
    Mutations: the bound left out; the bound counted by different ids."""
    found = await asked(EvidenceBatch([answer(1)] * 252), 2)
    assert found.answers == {"i0": UNKNOWN, "i1": UNKNOWN}
    reads: list[int] = []

    class Counting(str):
        __slots__ = ()
        __hash__ = str.__hash__

        def __eq__(self, other: object) -> bool:
            reads.append(1)
            return str.__eq__(self, other)

    given = [answer(1) for _ in range(253)]
    for one in given:
        own = vars(one)
        own[Counting("external_id")] = own.pop("external_id")
    reads.clear()
    with pytest.raises(ContractViolation):
        await asked(batch(given), 2)
    assert reads == []
    await asked(batch(given[:252]), 2)
    assert len(reads) >= 252


@pytest.mark.parametrize("wrong", ["none", "251", "twice", "without the call"])
async def test_the_core_makes_no_call_outside_its_rules(wrong: str) -> None:
    inner: Any = FakeConnector(FakeBackend())
    calls: list[int] = []
    if wrong != "without the call":

        async def permissions_of(source: Source, asked_for: tuple[ItemRef, ...]) -> EvidenceBatch:
            calls.append(len(asked_for))
            return EvidenceBatch([])

        inner.permissions_of = permissions_of
    connector = CheckedConnector(inner, "fake", NAMESPACES)
    given = {
        "none": (),
        "251": refs(251),
        "twice": (*refs(3), ItemRef("i0", "docs/other.md")),
        "without the call": refs(2),
    }[wrong]
    with pytest.raises(ValueError, match="permissions_of"):
        await connector.permissions_of(make_source(), given)
    assert calls == []
    if wrong == "251":
        await connector.permissions_of(make_source(), refs(250))
        assert calls == [250]


@pytest.mark.parametrize("call", ["fetch", "permissions", "permissions_of"])
async def test_the_connector_gets_copies_of_the_refs(call: str) -> None:
    """A ref it alters is not the engine's. Mutation: the core's own refs handed out."""
    kept: list[ItemRef] = []

    def alter(*given: ItemRef) -> None:
        for ref in given:
            kept.append(ref)
            object.__setattr__(ref, "external_id", "other")
            object.__setattr__(ref, "path", "other.md")

    class Altering(Answering):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            found = await super().fetch(source, item_ref)
            alter(item_ref)
            return found

        async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
            found = await super().permissions(source, item_ref)
            alter(item_ref)
            return found

        async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> Any:
            alter(*refs)
            return self.batch

    inner = Altering(EvidenceBatch([answer(0), answer(1)]))
    for name in ("i0", "i1"):
        inner.backend.add(name, f"{name}.md", b"x", principals=[group_of(1)])
    connector = CheckedConnector(inner, "fake", NAMESPACES)
    given = refs(2)
    if call == "fetch":
        assert (await connector.fetch(make_source(), given[0])).ref.external_id == "i0"
    elif call == "permissions":
        await connector.permissions(make_source(), given[0])
    else:
        assert (await connector.permissions_of(make_source(), given)).answers == truth(2)
    assert kept
    assert given == refs(2)


async def test_an_answer_altered_after_the_call_is_not_read_again() -> None:
    """What the connector still holds of its answer is no longer looked at."""
    given = [answer(0), answer(1)]
    found = await asked(EvidenceBatch(given), 2)
    for one in given:
        object.__setattr__(one.evidence, "principals", frozenset({Principal(group_of(9))}))
        object.__setattr__(one.evidence, "read_at", read_at(9))
        altered(one, external_id="i9")
    assert found.answers == truth(2)


async def test_a_source_of_another_type_is_refused() -> None:
    connector = CheckedConnector(Answering(EvidenceBatch([])), "fake", NAMESPACES)
    with pytest.raises(ContractViolation, match="not of this connector's type"):
        await connector.permissions_of(make_source("other"), refs(2))


# --- decision 6: the limit ------------------------------------------------------------------------


class OwnLimit(RateLimited):
    """A subclass whose number cannot be read."""

    def __init__(self) -> None:
        super().__init__(5)
        self.note = CANARY

    def __getattribute__(self, name: str) -> Any:
        if name == "retry_after":
            raise RuntimeError(CANARY)
        return super().__getattribute__(name)


@pytest.mark.parametrize(("limit", "seconds"), [(RateLimited(60), 60), (OwnLimit(), None)])
async def test_beside_a_limit_the_items_without_an_answer_are_missing(
    limit: RateLimited, seconds: int | None
) -> None:
    """The limit is the core's own, with the number alone. Mutations: an item without an answer
    ``unknown``; an answered one left out."""
    given = [answer(1), EvidenceAnswer("i3", outcome="failed"), answer(2), answer(2)]
    found = await asked(EvidenceBatch(given, limit), 5)
    assert found.answers == {"i1": true(1), "i3": ERROR, "i2": UNKNOWN}
    assert found.limit is not limit
    assert type(found.limit) is RateLimited
    assert vars(found.limit) == {"retry_after": seconds}
    assert (found.limit.__cause__, found.limit.__context__) == (None, None)


@pytest.mark.parametrize("strangers", [0, 2])
async def test_a_limit_without_an_answer_is_a_bare_one(strangers: int) -> None:
    given = [EvidenceAnswer(f"other-{n}", outcome="unknown") for n in range(strangers)]
    limit = RateLimited(60)
    with pytest.raises(RateLimited) as info:
        await asked(EvidenceBatch(given, limit), 2)
    assert info.value is not limit
    assert (type(info.value), info.value.retry_after) == (RateLimited, 60)
    assert info.value.__context__ is None


# --- decision 1 and criterion 10: whether a connector has the call --------------------------------


def with_call(value: object) -> FakeConnector:
    connector = FakeConnector(FakeBackend())
    connector.permissions_of = value  # type: ignore[attr-defined]
    return connector


@pytest.mark.parametrize("value", [5, None, "permissions_of"])
def test_a_call_that_cannot_be_called_is_refused_when_the_connector_is_built(value: object) -> None:
    with pytest.raises(RegistryError, match="permissions_of cannot be called"):
        CheckedConnector(with_call(value), "fake", NAMESPACES)


def test_a_call_that_cannot_be_read_is_refused_with_fixed_text() -> None:
    class Unreadable(FakeConnector):
        @property
        def permissions_of(self) -> object:
            raise RuntimeError(CANARY)

    with pytest.raises(RegistryError) as info:
        CheckedConnector(Unreadable(FakeBackend()), "fake", NAMESPACES)
    assert CANARY not in str(info.value)
    assert (info.value.__cause__, info.value.__context__) == (None, None)


async def test_the_call_is_looked_up_once() -> None:
    inner = Answering(EvidenceBatch([answer(0)]))
    connector = CheckedConnector(inner, "fake", NAMESPACES)
    assert connector.answers_groups
    inner.permissions_of = 5  # type: ignore[assignment, method-assign]
    assert (await connector.permissions_of(make_source(), refs(1))).answers == truth(1)
    assert not CheckedConnector(FakeConnector(FakeBackend()), "fake", NAMESPACES).answers_groups
