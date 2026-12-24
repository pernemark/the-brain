"""M02-12 criteria 7 and 8: the rebuild reads the class's fields, and the registry guards every
call into a connector's own code. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core import connector_rebuild
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ContractViolation,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
    Registry,
    RegistryError,
)
from brain.testing.fake_connector import FakeBackend, FakeConnector

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY"


def ref() -> ItemRef:
    return ItemRef("a", "docs/a.md", "rev-1")


def change() -> Change:
    return Change("added", "a", "k1", "docs/a.md", "rev-1", title="Alpha", collection_id="c1")


def collection() -> DiscoveredCollection:
    return DiscoveredCollection("c1", "Docs")


def item(the_ref: ItemRef | None = None) -> DiscoveredItem:
    return DiscoveredItem(the_ref or ref(), "c1", "skipped", "media type not indexed")


def fetched(the_ref: ItemRef | None = None) -> FetchedItem:
    return FetchedItem(
        ref=the_ref or ref(),
        source_revision="rev-1",
        content=b"alpha",
        media_type="text/plain",
        title="Alpha",
        path="docs/a.md",
        canonical_url="https://example.invalid/items/a",
        owner="owner-1",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def rebuild_change(value: Change) -> Change:
    return connector_rebuild.change_batch(ChangeBatch([value], Checkpoint("1"), True)).changes[0]


def rebuild_collection(value: DiscoveredCollection) -> DiscoveredCollection:
    return asyncio.run(connector_rebuild.discovery(Discovery([value], []))).collections[0]


def rebuild_item(value: DiscoveredItem) -> DiscoveredItem:
    return asyncio.run(connector_rebuild.discovery(Discovery([collection()], [value]))).items[0]


def rebuild_ref_in_item(value: ItemRef) -> ItemRef:
    return rebuild_item(item(value)).ref


def rebuild_ref_in_fetched(value: ItemRef) -> ItemRef:
    return connector_rebuild.fetched(fetched(value)).ref


def rebuild_fetched(value: FetchedItem) -> FetchedItem:
    return connector_rebuild.fetched(value)


CASES: dict[str, tuple[Callable[[], Any], Callable[[Any], Any]]] = {
    "ItemRef in a DiscoveredItem": (ref, rebuild_ref_in_item),
    "ItemRef in a FetchedItem": (ref, rebuild_ref_in_fetched),
    "Change": (change, rebuild_change),
    "DiscoveredCollection": (collection, rebuild_collection),
    "DiscoveredItem": (item, rebuild_item),
    "FetchedItem": (fetched, rebuild_fetched),
}


def init_fields(value: object) -> list[str]:
    return [f.name for f in dataclasses.fields(type(value)) if f.init]  # type: ignore[arg-type]


def shadowed_cases() -> list[Any]:
    params = []
    for name, (make, rebuild) in CASES.items():
        for omitted in init_fields(make()):
            params.append(pytest.param(make, rebuild, omitted, id=f"{name} without {omitted}"))
    return params


@pytest.mark.parametrize(("make", "rebuild", "omitted"), shadowed_cases())
def test_a_shadowed_field_list_never_gives_a_class_default(
    make: Callable[[], Any], rebuild: Callable[[Any], Any], omitted: str
) -> None:
    # Mutation: restore dataclasses.replace(<instance>); the cases of a field with a class
    # default (Change.title, ItemRef.source_revision, DiscoveredItem.reason, ...) turn red.
    value = make()
    shadow = {k: v for k, v in type(value).__dataclass_fields__.items() if k != omitted}
    object.__setattr__(value, "__dataclass_fields__", shadow)
    try:
        rebuilt = rebuild(value)
    except ContractViolation:
        return
    for name in init_fields(rebuilt):
        mine, theirs = getattr(rebuilt, name), vars(value)[name]
        if name == "ref":
            assert dataclasses.astuple(mine) == dataclasses.astuple(theirs)
        else:
            assert mine == theirs, name


@pytest.mark.parametrize(
    ("make", "rebuild", "field"),
    [
        (change, rebuild_change, "collection_id"),
        (change, rebuild_change, "title"),
        (ref, rebuild_ref_in_item, "source_revision"),
        (ref, rebuild_ref_in_fetched, "source_revision"),
        (item, rebuild_item, "reason"),
    ],
    ids=[
        "Change.collection_id",
        "Change.title",
        "ItemRef.source_revision (item)",
        "ItemRef.source_revision (fetched)",
        "DiscoveredItem.reason",
    ],
)
def test_a_deleted_field_with_a_class_default_is_a_violation(
    make: Callable[[], Any], rebuild: Callable[[Any], Any], field: str
) -> None:
    value = make()
    object.__delattr__(value, field)
    with pytest.raises(ContractViolation) as info:
        rebuild(value)
    assert info.value.__context__ is None


def test_an_unshadowed_value_rebuilds_equal() -> None:
    for make, rebuild in CASES.values():
        value = make()
        assert rebuild(value) == value


# --- criterion 8: the registry guard ------------------------------------------------------------


def assert_registry_error(info: pytest.ExceptionInfo[RegistryError]) -> None:
    assert type(info.value) is RegistryError
    assert CANARY not in str(info.value)
    assert CANARY not in repr(info.value)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def failing_factory() -> FakeConnector:
    raise RuntimeError(CANARY)


class TypeRaises(FakeConnector):
    """``connector_type`` raises from the read numbered ``raise_from`` on (1 is the first)."""

    raise_from = 1
    count = 0

    @property
    def connector_type(self) -> str:
        TypeRaises.count += 1
        if TypeRaises.count >= self.raise_from:
            raise ValueError(CANARY)
        return "fake"

    @connector_type.setter
    def connector_type(self, value: str) -> None:
        pass


class NamespacesRaise(FakeConnector):
    """``principal_namespaces`` raises from the read numbered ``raise_from`` on."""

    raise_from = 1
    count = 0

    @property
    def principal_namespaces(self) -> frozenset[str]:
        NamespacesRaise.count += 1
        if NamespacesRaise.count >= self.raise_from:
            raise ValueError(CANARY)
        return frozenset({"fake"})

    @principal_namespaces.setter
    def principal_namespaces(self, value: frozenset[str]) -> None:
        pass


def test_a_raising_factory_at_registration() -> None:
    # Mutation: remove the guard around factory() in register; a bare RuntimeError.
    registry = Registry()
    with pytest.raises(RegistryError) as info:
        registry.register("fake", failing_factory)
    assert_registry_error(info)
    assert registry.types() == frozenset()
    registry.register("fake", lambda: FakeConnector(FakeBackend()))  # nothing was claimed
    assert registry.types() == {"fake"}


def test_a_raising_factory_at_build() -> None:
    registry = Registry()
    calls: list[int] = []

    def factory() -> FakeConnector:
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError(CANARY)
        return FakeConnector(FakeBackend())

    registry.register("fake", factory)
    with pytest.raises(RegistryError) as info:
        registry.get("fake")()
    assert_registry_error(info)


@pytest.mark.parametrize("cls", [TypeRaises, NamespacesRaise])
def test_a_raising_attribute_at_registration(cls: Any) -> None:
    cls.count, cls.raise_from = 0, 1
    registry = Registry()
    with pytest.raises(RegistryError) as info:
        registry.register("fake", lambda: cls(FakeBackend()))
    assert_registry_error(info)
    assert registry.types() == frozenset()


@pytest.mark.parametrize("cls", [TypeRaises, NamespacesRaise])
def test_a_raising_attribute_at_build(cls: Any) -> None:
    # Mutation: remove the guard around the attribute read in CheckedConnector; a bare ValueError.
    cls.count, cls.raise_from = 0, 2  # the probe's read at registration answers; the next raises
    registry = Registry()
    registry.register("fake", lambda: cls(FakeBackend()))
    with pytest.raises(RegistryError) as info:
        registry.get("fake")()
    assert_registry_error(info)
