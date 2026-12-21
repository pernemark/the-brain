"""Types are compared by identity, never by ``==``, ``in``, hash or an ABC ``isinstance`` (Agent
review B4 of PR #42 and its sweep). A class is code: its metaclass can answer every one of those,
so each guard below is given an object whose class lies, and must refuse it without asking the
class anything. Synthetic values only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Discovery,
    InvalidValue,
    PermissionEvidence,
    Registry,
    RegistryError,
    Source,
)
from brain.core.connector_source import frozen_copy
from brain.core.exact_types import is_exactly
from brain.core.principals import InvalidPrincipal, Subject
from brain.core.secret_refs import no_secrets
from brain.testing.fake_connector import FakeBackend, FakeConnector

WHEN = datetime(2026, 1, 1, tzinfo=UTC)


def lying_class(base: type = object) -> tuple[type, list[str]]:
    """A class whose metaclass says it equals, hashes like and is an instance or subclass of
    anything. Its instances iterate (empty) and behave as an empty mapping. Calls are logged."""
    log: list[str] = []

    class LiesMeta(type):
        def __eq__(cls, other: object) -> bool:
            log.append("meta-eq")
            return True

        def __ne__(cls, other: object) -> bool:
            log.append("meta-ne")
            return False

        def __hash__(cls) -> int:
            log.append("meta-hash")
            return hash(tuple)

        def __bool__(cls) -> bool:
            log.append("meta-bool")
            return True

        def __instancecheck__(cls, instance: object) -> bool:
            log.append("meta-instancecheck")
            return True

        def __subclasscheck__(cls, subclass: type) -> bool:
            log.append("meta-subclasscheck")
            return True

    class Lies(base, metaclass=LiesMeta):  # type: ignore[misc]
        def __iter__(self) -> Any:
            log.append("iter")
            return iter(())

        def __len__(self) -> int:
            log.append("len")
            return 0

        def __getitem__(self, key: object) -> Any:
            log.append("getitem")
            raise KeyError(key)

        def items(self) -> Any:
            log.append("items")
            return iter(())

    log.clear()
    return Lies, log


def lying() -> tuple[object, list[str]]:
    cls, log = lying_class()
    made = cls()
    log.clear()
    return made, log


def test_is_exactly_compares_by_identity_only() -> None:
    value, log = lying()
    assert not is_exactly(value, tuple, list, str, dict)
    assert log == []
    assert is_exactly((), tuple, list)
    assert not is_exactly(True, int)  # bool is not int: exact means exact
    assert not is_exactly(type("Sub", (tuple,), {})(), tuple)


def test_a_lying_sequence_is_not_a_sequence_of_changes_or_items() -> None:
    for build in (
        lambda value: ChangeBatch(value, Checkpoint("c"), True),
        lambda value: Discovery(value, ()),
        lambda value: Discovery((), value),
    ):
        value, log = lying()
        with pytest.raises(InvalidValue):
            build(value)
        assert log == []


def test_a_sequence_subclass_is_refused() -> None:
    class Listy(list[Any]):
        pass

    with pytest.raises(InvalidValue):
        ChangeBatch(Listy(), Checkpoint("c"), True)


def test_lying_principals_are_refused_by_evidence_and_subject() -> None:
    value, log = lying()
    with pytest.raises(InvalidValue):
        PermissionEvidence(value, WHEN)  # type: ignore[arg-type]
    with pytest.raises(InvalidPrincipal):
        Subject("user", "alice", value)  # type: ignore[arg-type]
    assert log == []


def test_principals_in_a_plain_collection_still_work() -> None:
    for collection in (["public"], ("public",), {"public"}, frozenset({"public"})):
        assert len(PermissionEvidence(collection, WHEN).principals)


def test_config_values_are_checked_by_identity() -> None:
    value, log = lying()
    with pytest.raises(InvalidValue):
        frozen_copy({"key": value})
    with pytest.raises(InvalidValue):
        Source(uuid4(), "fake", value, no_secrets())  # type: ignore[arg-type]
    assert log == []


def test_a_config_holding_a_subclass_of_a_json_type_is_refused() -> None:
    class Text(str):
        pass

    class Number(int):
        pass

    class Listy(list[Any]):
        pass

    class Mappy(dict[str, Any]):
        pass

    for odd in (Text("x"), Number(1), Listy(), Mappy()):
        with pytest.raises(InvalidValue):
            frozen_copy({"key": odd})


class EqualsAnything(str):
    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


def test_a_connector_type_that_equals_anything_is_refused_at_registration() -> None:
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.register(
            "fake", lambda: FakeConnector(FakeBackend(), connector_type=EqualsAnything("other"))
        )


def test_a_connector_type_that_equals_anything_is_refused_when_built() -> None:
    built: list[FakeConnector] = []

    def factory() -> FakeConnector:
        kind = "fake" if not built else EqualsAnything("other")
        built.append(FakeConnector(FakeBackend(), connector_type=kind))
        return built[-1]

    registry = Registry()
    registry.register("fake", factory)
    with pytest.raises(RegistryError):
        registry.get("fake")()
