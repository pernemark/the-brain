"""Timestamps from connectors and identity adapters are normalised to stdlib UTC (Security review
B3 of PR #42): a ``tzinfo`` subclass is refused without ever being called, and what the core keeps
is a new ``datetime`` with ``timezone.utc``. Synthetic values only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    FetchedItem,
    InvalidValue,
    ItemRef,
    PermissionEvidence,
    Registry,
    Source,
)
from brain.core.identity import AuthenticationFailed, Caller, authenticate
from brain.core.principals import InvalidPrincipal
from brain.core.utc_times import to_utc
from brain.testing.connector_contract import ContractFailure, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-TZ"
PAST = datetime(2026, 1, 1, 12, 0)


class RaisesLater(tzinfo):
    """Offset 0 on the first call, then raises with a canary in its text."""

    def __init__(self) -> None:
        self.calls = 0

    def utcoffset(self, dt: datetime | None) -> timedelta:
        self.calls += 1
        if self.calls > 1:
            raise RuntimeError(CANARY)
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return CANARY


class Shifting(tzinfo):
    """Offset 0 for the check, then 23 hours behind: a past time read later as a future one."""

    def __init__(self) -> None:
        self.calls = 0

    def utcoffset(self, dt: datetime | None) -> timedelta:
        self.calls += 1
        return timedelta(0) if self.calls == 1 else timedelta(hours=-23)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "shifting"


class SubclassOfTimezone(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "other"


class SneakyDatetime(datetime):
    def __gt__(self, other: object) -> bool:
        return False


def foreign_times() -> dict[str, tuple[Any, tzinfo | None]]:
    raising, shifting = RaisesLater(), Shifting()
    return {
        "tzinfo raising after the first call": (PAST.replace(tzinfo=raising), raising),
        "stateful tzinfo shifting the value": (PAST.replace(tzinfo=shifting), shifting),
        "another tzinfo subclass": (PAST.replace(tzinfo=SubclassOfTimezone()), None),
        "datetime subclass": (SneakyDatetime(2026, 1, 1, tzinfo=UTC), None),
        "naive": (PAST, None),
        "edge of the range": (datetime.min.replace(tzinfo=timezone(timedelta(hours=1))), None),
    }


FOREIGN = list(foreign_times())


def calls(tz: tzinfo | None) -> int:
    return getattr(tz, "calls", 0)


# --- the rule ------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", FOREIGN)
def test_to_utc_refuses_without_calling_a_foreign_tzinfo(case: str) -> None:
    value, tz = foreign_times()[case]
    assert to_utc(value) is None
    assert calls(tz) == 0


def test_to_utc_builds_a_new_stdlib_utc_datetime() -> None:
    plus_two = datetime(2026, 1, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    normalised = to_utc(plus_two)
    assert normalised == plus_two
    assert normalised is not plus_two
    assert type(normalised) is datetime
    assert normalised is not None
    assert normalised.tzinfo is UTC
    assert (normalised.hour, normalised.minute) == (12, 0)


# --- constructors --------------------------------------------------------------------------------


def fetched_at(value: object) -> FetchedItem:
    return FetchedItem(
        ItemRef("a", "a.md", "r1"),
        "r1",
        b"a",
        "text/plain",
        "a",
        "a.md",
        "https://example.invalid/a",
        None,
        value,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("case", FOREIGN)
def test_constructors_refuse_a_foreign_time(case: str) -> None:
    value, tz = foreign_times()[case]
    with pytest.raises(InvalidValue):
        PermissionEvidence(["public"], value)
    with pytest.raises(InvalidValue):
        fetched_at(value)
    with pytest.raises(InvalidPrincipal):
        Caller("user", "alice", value)
    assert calls(tz) == 0


def test_constructors_keep_a_new_utc_time_never_the_given_one() -> None:
    plus_two = datetime(2026, 1, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    for kept in (
        PermissionEvidence(["public"], plus_two).read_at,
        fetched_at(plus_two).fetched_at,
        Caller("user", "alice", plus_two).expires_at,
    ):
        assert kept == plus_two
        assert kept.tzinfo is UTC


# --- through the registry and the kit -----------------------------------------------------------


def checked(cls: type[FakeConnector]) -> Any:
    backend = FakeBackend()
    backend.add("a", "a.md", b"a", principals=["public"])
    registry = Registry()
    registry.register("fake", lambda: cls(backend))
    return registry.get("fake")()


def evidence_with(make: Any) -> type[FakeConnector]:
    class Sets(FakeConnector):
        async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
            evidence = await super().permissions(source, item_ref)
            object.__setattr__(evidence, "read_at", make())
            return evidence

    return Sets


def fetched_with(make: Any) -> type[FakeConnector]:
    class Sets(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            item = await super().fetch(source, item_ref)
            object.__setattr__(item, "fetched_at", make())
            return item

    return Sets


def assert_clean(error: BaseException) -> None:
    assert error.__context__ is None
    assert error.__cause__ is None
    assert CANARY not in str(error)
    assert CANARY not in repr(error)


@pytest.mark.parametrize("case", FOREIGN)
async def test_a_foreign_read_at_set_after_construction_is_refused_by_the_registry(
    case: str,
) -> None:
    value, tz = foreign_times()[case]
    with pytest.raises(ContractViolation) as info:
        await checked(evidence_with(lambda: value)).permissions(make_source(), ItemRef("a"))
    assert_clean(info.value)
    assert calls(tz) == 0


@pytest.mark.parametrize("case", FOREIGN)
async def test_a_foreign_fetched_at_set_after_construction_is_refused_by_the_registry(
    case: str,
) -> None:
    value, tz = foreign_times()[case]
    with pytest.raises(ContractViolation) as info:
        await checked(fetched_with(lambda: value)).fetch(make_source(), ItemRef("a"))
    assert_clean(info.value)
    assert calls(tz) == 0


class BuildsEvidenceWithForeignTime(FakeConnector):
    """Uses the normal constructor, which now refuses the time inside the connector."""

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        return PermissionEvidence(["public"], PAST.replace(tzinfo=RaisesLater()))


async def test_a_foreign_time_through_the_constructor_is_a_fixed_text_failure() -> None:
    with pytest.raises(ConnectorError) as info:
        await checked(BuildsEvidenceWithForeignTime).permissions(make_source(), ItemRef("a"))
    assert str(info.value) == "the connector failed"
    assert_clean(info.value)


async def test_the_registry_hands_on_stdlib_utc_times() -> None:
    plus_two = datetime.now(timezone(timedelta(hours=2))) - timedelta(minutes=1)
    connector = checked(evidence_with(lambda: plus_two))
    evidence = await connector.permissions(make_source(), ItemRef("a"))
    assert evidence.read_at.tzinfo is UTC
    item = await checked(fetched_with(lambda: plus_two)).fetch(make_source(), ItemRef("a"))
    assert item.fetched_at.tzinfo is UTC


async def kit_fails(cls: type[FakeConnector]) -> ContractFailure:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: cls(backend), standard_scenario(backend))
    assert CANARY not in str(info.value)
    return info.value


@pytest.mark.parametrize("tz_type", [RaisesLater, Shifting])
async def test_the_kit_refuses_a_foreign_read_at_without_calling_it(tz_type: type) -> None:
    made: list[tzinfo] = []

    def make() -> datetime:
        made.append(tz_type())
        return PAST.replace(tzinfo=made[-1])

    failure = await kit_fails(evidence_with(make))
    assert failure.rule == "evidence-read-at"
    assert all(calls(tz) == 0 for tz in made)


@pytest.mark.parametrize("tz_type", [RaisesLater, Shifting])
async def test_the_kit_refuses_a_foreign_fetched_at_without_calling_it(tz_type: type) -> None:
    made: list[tzinfo] = []

    def make() -> datetime:
        made.append(tz_type())
        return PAST.replace(tzinfo=made[-1])

    failure = await kit_fails(fetched_with(make))
    assert failure.rule == "value-type"
    assert all(calls(tz) == 0 for tz in made)


# --- Caller.expires_at from an identity adapter -------------------------------------------------


class Answers:
    def __init__(self, caller: object) -> None:
        self.caller = caller

    async def authenticate(self, credentials: str) -> Any:
        return self.caller


@pytest.mark.parametrize("case", FOREIGN)
async def test_a_foreign_expiry_set_after_construction_is_refused(case: str) -> None:
    value, tz = foreign_times()[case]
    caller = Caller("user", "alice", datetime(2999, 1, 1, tzinfo=UTC))
    object.__setattr__(caller, "expires_at", value)
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(Answers(caller), "token")
    assert_clean(info.value)
    assert calls(tz) == 0


async def test_authenticate_returns_a_stdlib_utc_expiry() -> None:
    later = datetime(2999, 1, 1, 2, 0, tzinfo=timezone(timedelta(hours=2)))
    caller = await authenticate(Answers(Caller("user", "alice", later)), "token")
    assert caller.expires_at == later
    assert caller.expires_at.tzinfo is UTC
