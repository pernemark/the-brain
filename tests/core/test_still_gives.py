"""The optional call ``still_gives`` as the core hands it out (``docs/work/M12-99.md`` criteria 2
to 4) and ``PermissionEvidence.at_one_moment`` (its amendment). Synthetic values only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core.connector_api import (
    MAX_STILL_GIVES,
    CheckedConnector,
    ConnectorError,
    ContractViolation,
    EvidenceAnswer,
    EvidenceBatch,
    ItemDenied,
    ItemGone,
    ItemRef,
    KnownItemsUnavailable,
    PermissionEvidence,
    RateLimited,
    Registry,
    RegistryError,
    Source,
)
from brain.core.connector_errors import InvalidValue
from brain.core.known_binding import BoundConnector
from brain.testing.fake_connector import (
    FakeBackend,
    FakeConnector,
    FakeConnectorWithoutStillGives,
    GroupedFakeConnector,
    make_source,
    revision_of,
)

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-STILL"
Refs = tuple[ItemRef, ...]
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def backend() -> FakeBackend:
    found = FakeBackend()
    found.add("a", "docs/a.md", b"alpha", principals=["fake:group/r"])
    found.add("b", "docs/b.md", b"bravo", principals=["public"])
    return found


def ref(external_id: str = "a", path: str | None = "docs/a.md", revision: str | None = "r") -> Any:
    return ItemRef(external_id, path, revision)


REFS = (
    ref("a", "docs/a.md", revision_of(b"alpha")),
    ref("b", "docs/b.md", revision_of(b"bravo")),
)


def checked(cls: type[FakeConnectorWithoutStillGives], fake: FakeBackend) -> CheckedConnector:
    registry = Registry()
    registry.register("fake", lambda: cls(fake))
    return registry.get("fake")()


def answering(answer: Callable[[Refs], Any]) -> type[FakeConnector]:
    class Answering(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> Any:
            return answer(refs)

    return Answering


def raising(error: BaseException) -> type[FakeConnector]:
    def answer(refs: Refs) -> Any:
        raise error

    return answering(answer)


async def asked(cls: type[FakeConnector], refs: Refs = REFS) -> frozenset[str]:
    return await checked(cls, backend()).still_gives(make_source(), refs)


async def test_the_fake_answers_by_content_and_path() -> None:
    fake = backend()
    connector = checked(FakeConnector, fake)
    assert connector.answers_still_gives
    assert await connector.still_gives(make_source(), REFS) == {"a", "b"}
    fake.change("a", b"alpha 2")
    fake.rename("b", "docs/c.md")
    assert await connector.still_gives(make_source(), REFS) == frozenset()


async def test_a_connector_without_the_call_is_not_asked() -> None:
    connector = checked(FakeConnectorWithoutStillGives, backend())
    assert not connector.answers_still_gives
    with pytest.raises(ValueError, match="only by its rules"):
        await connector.still_gives(make_source(), REFS)


# --- criterion 2: the check -----------------------------------------------------------------------


class SetSubclass(frozenset[str]):
    def __iter__(self) -> Any:
        raise RuntimeError(CANARY)

    def __len__(self) -> int:
        raise RuntimeError(CANARY)


class Text(str):
    pass


@pytest.mark.parametrize(
    "answer",
    [
        {"a"},
        ["a"],
        ("a",),
        None,
        SetSubclass({"a"}),
        frozenset({"a", 1}),
        frozenset({"a", Text("b")}),
        frozenset({"a", *(f"x{n}" for n in range(MAX_STILL_GIVES))}),  # 51 entries
    ],
    ids=["set", "list", "tuple", "none", "subclass", "a number", "a str subclass", "51 entries"],
)
async def test_an_answer_that_is_not_one_gives_nobody(
    answer: object, caplog: pytest.LogCaptureFixture
) -> None:
    assert await asked(answering(lambda refs: answer)) == frozenset()
    assert CANARY not in str([record.__dict__ for record in caplog.records])


async def test_fifty_entries_are_read_and_an_id_not_asked_for_is_dropped_and_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    others = [f"{CANARY}-{n}" for n in range(MAX_STILL_GIVES - 1)]
    assert await asked(answering(lambda refs: frozenset({"a", *others}))) == {"a"}
    assert CANARY not in str([record.__dict__ for record in caplog.records])


@pytest.mark.parametrize(
    "refs",
    [
        (),
        tuple(ref(f"i{n}") for n in range(MAX_STILL_GIVES + 1)),
        (ref("a"), ref("a", "docs/other.md")),
        (ref(path=None),),
        (ref(revision=None),),
        [ref()],
        ("a",),
    ],
    ids=["none", "51", "one id twice", "no path", "no revision", "a list", "not a ref"],
)
async def test_a_call_that_is_not_one_is_refused_before_the_connector(refs: Any) -> None:
    seen: list[Refs] = []

    def answer(given: Refs) -> frozenset[str]:
        seen.append(given)
        return frozenset()

    with pytest.raises(ValueError, match="only by its rules"):
        await asked(answering(answer), refs)
    assert not seen


async def test_fifty_refs_are_asked() -> None:
    refs = tuple(ref(f"i{n}") for n in range(MAX_STILL_GIVES))
    given = frozenset(r.external_id for r in refs)
    assert await asked(answering(lambda got: given), refs) == given


async def test_another_types_source_is_refused() -> None:
    with pytest.raises(ContractViolation):
        await checked(FakeConnector, backend()).still_gives(make_source("other"), REFS)


# --- criterion 3: errors --------------------------------------------------------------------------


class Custom(BaseException):
    pass


@pytest.mark.parametrize(
    "error",
    [
        ConnectorError(CANARY),
        ItemGone(CANARY),
        ItemDenied(CANARY),
        KnownItemsUnavailable(),
        RuntimeError(CANARY),
        Custom(CANARY),
        BaseExceptionGroup(CANARY, [RateLimited(1)]),
        GeneratorExit(),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_an_error_gives_nobody_and_its_text_appears_nowhere(
    error: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert await asked(raising(error)) == frozenset()
    assert "nobody is given" in caplog.text
    logged = caplog.text + str([record.__dict__ for record in caplog.records])
    assert CANARY not in logged


async def test_a_rate_limit_comes_out_as_the_cores_own_class() -> None:
    class Theirs(RateLimited):
        pass

    error = Theirs(17)
    error.add_note(CANARY)
    with pytest.raises(RateLimited) as info:
        await asked(raising(error))
    assert type(info.value) is RateLimited
    assert info.value.retry_after == 17
    assert info.value.__context__ is None
    assert info.value.__cause__ is None


async def test_a_cancellation_goes_through() -> None:
    started = asyncio.Event()

    class Waiting(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
            started.set()
            await asyncio.sleep(3600)
            return frozenset()

    task = asyncio.create_task(asked(Waiting))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- criterion 4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [3, None, "yes"])
def test_a_still_gives_that_cannot_be_called_is_refused_when_built(value: object) -> None:
    class Wrong(FakeConnectorWithoutStillGives):
        still_gives = value

    with pytest.raises(RegistryError, match="still_gives cannot be called"):
        checked(Wrong, backend())


def test_a_still_gives_that_cannot_be_read_is_refused_when_built() -> None:
    class Wrong(FakeConnectorWithoutStillGives):
        @property
        def still_gives(self) -> object:
            raise RuntimeError(CANARY)

    with pytest.raises(RegistryError) as info:
        checked(Wrong, backend())
    assert CANARY not in str(info.value)
    assert info.value.__context__ is None


async def test_refs_the_connector_alters_change_nothing_of_the_cores() -> None:
    def alter(given: Refs) -> frozenset[str]:
        for index, one in enumerate(given):
            object.__setattr__(one, "external_id", f"forged-{index}")
            object.__setattr__(one, "source_revision", "forged")
        return frozenset({"forged-0", "forged-1", "a"})

    refs = tuple(replace(one) for one in REFS)
    assert await asked(answering(alter), refs) == {"a"}  # judged by the ids of before the call
    assert refs == REFS


async def test_the_binding_gives_the_call_a_view_for_that_call_only() -> None:
    views: list[Any] = []

    class Looking(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
            views.append(source.known)
            assert source.known.available
            return await super().still_gives(source, refs)

    def no_read() -> Any:
        raise AssertionError("nothing is read")

    bound = BoundConnector(checked(Looking, backend()), no_read)
    assert bound.answers_still_gives
    assert await bound.still_gives(make_source(), REFS) == {"a", "b"}
    with pytest.raises(KnownItemsUnavailable):
        await views[0].lookup(["a"])


# --- the amendment: at one moment -----------------------------------------------------------------


class Raises:
    def __bool__(self) -> bool:
        raise RuntimeError(CANARY)

    def __eq__(self, other: object) -> bool:
        raise RuntimeError(CANARY)

    __hash__ = object.__hash__


NOT_BOOLS = [1, 0, None, "yes", Raises()]
IDS = ["one", "zero", "none", "string", "raising"]


def evidence(value: object = ...) -> PermissionEvidence:
    """Evidence whose ``at_one_moment`` is altered after construction, as a connector can."""
    found = PermissionEvidence(["public"], NOW)
    if value is not ...:
        object.__setattr__(found, "at_one_moment", value)
    return found


def deleted() -> PermissionEvidence:
    found = PermissionEvidence(["public"], NOW)
    object.__delattr__(found, "at_one_moment")
    return found


def test_evidence_that_says_nothing_is_not_at_one_moment() -> None:
    assert PermissionEvidence(["public"], NOW).at_one_moment is False
    assert PermissionEvidence(["public"], NOW, at_one_moment=True).at_one_moment is True
    assert "moment" not in repr(PermissionEvidence(["public"], NOW, at_one_moment=True))


@pytest.mark.parametrize("value", NOT_BOOLS, ids=IDS)
def test_the_constructor_takes_exactly_a_bool(value: Any) -> None:
    with pytest.raises(InvalidValue):
        PermissionEvidence(["public"], NOW, at_one_moment=value)


def scripted(given: Callable[[str], PermissionEvidence]) -> type[FakeConnector]:
    class Scripted(GroupedFakeConnector):
        async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
            return given(item_ref.external_id)

        async def permissions_of(self, source: Source, refs: Refs) -> EvidenceBatch:
            return EvidenceBatch(
                [EvidenceAnswer(r.external_id, given(r.external_id)) for r in refs]
            )

    return Scripted


@pytest.mark.parametrize("said", [True, False])
async def test_both_calls_carry_what_was_said(said: bool) -> None:
    fake = backend()
    fake.at_one_moment = said
    connector = checked(GroupedFakeConnector, fake)
    assert (await connector.permissions(make_source(), REFS[0])).at_one_moment is said
    answers = (await connector.permissions_of(make_source(), REFS)).answers
    assert [answer.at_one_moment for answer in answers.values()] == [said, said]


@pytest.mark.parametrize(
    "bad",
    [lambda v=value: evidence(v) for value in NOT_BOOLS] + [deleted],
    ids=[*IDS, "deleted"],
)
async def test_what_is_not_a_bool_is_refused_in_both_calls(
    bad: Callable[[], PermissionEvidence],
) -> None:
    cls = scripted(lambda external_id: bad() if external_id == "a" else evidence(True))
    connector = checked(cls, backend())
    with pytest.raises(ContractViolation) as info:
        await connector.permissions(make_source(), REFS[0])
    assert CANARY not in str(info.value)
    answers = (await connector.permissions_of(make_source(), REFS)).answers
    assert (answers["a"].status, answers["a"].principals) == ("error", ())
    assert (answers["b"].status, answers["b"].at_one_moment) == ("known", True)
