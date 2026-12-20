"""The connector registry and the checked connectors it hands out (M02-2 criterion 6).

The core never takes a connector's output on its word: a spoofed namespace, another item's ref, a
wrong type or a raw exception is turned into a :class:`ContractViolation` or a fixed-text
:class:`ConnectorError`, never into evidence. Synthetic values only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    ContractViolation,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    Registry,
    RegistryError,
    Source,
    SourceLimits,
)
from brain.core.connector_registry import declared_namespaces
from brain.core.secret_refs import no_secrets
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source

pytestmark = pytest.mark.anyio
SENTINEL = "sentinel-principal-c0de"


def backend_with(principals: list[str]) -> FakeBackend:
    backend = FakeBackend()
    backend.add("a", "docs/a.md", b"alpha", principals=principals)
    backend.add("b", "docs/b.md", b"bravo", principals=["public"])
    return backend


def registered(backend: FakeBackend, **kwargs: Any) -> tuple[Registry, str]:
    registry = Registry()
    connector_type = kwargs.get("connector_type", "fake")
    registry.register(connector_type, lambda: FakeConnector(backend, **kwargs))
    return registry, connector_type


def source(connector_type: str = "fake") -> Source:
    return make_source(connector_type)


# --- register and get -----------------------------------------------------------------------------


async def test_register_and_get_build_checked_connectors() -> None:
    registry, _ = registered(backend_with(["fake:group/r"]))
    connector = registry.get("fake")()
    assert isinstance(connector, CheckedConnector)
    assert connector.connector_type == "fake"
    assert connector.principal_namespaces == frozenset({"fake"})
    assert registry.types() == frozenset({"fake"})
    evidence = await connector.permissions(source(), ItemRef("a"))
    assert evidence.principal_strings() == ["fake:group/r"]


def test_registering_a_type_twice_raises() -> None:
    registry, _ = registered(FakeBackend())
    with pytest.raises(RegistryError):
        registry.register("fake", lambda: FakeConnector(FakeBackend()))


def test_registering_a_type_twice_raises_even_without_namespaces() -> None:
    registry = Registry()
    registry.register(
        "fake", lambda: FakeConnector(FakeBackend(), principal_namespaces=frozenset())
    )
    with pytest.raises(RegistryError, match="already registered"):
        registry.register(
            "fake", lambda: FakeConnector(FakeBackend(), principal_namespaces=frozenset())
        )


def test_an_unknown_type_raises() -> None:
    with pytest.raises(RegistryError):
        Registry().get("nope")


@pytest.mark.parametrize(
    "namespaces",
    [
        frozenset({"service"}),
        frozenset({"user"}),
        frozenset({"public"}),
        frozenset({"fake", "service"}),
        frozenset({"Fake"}),
        frozenset({""}),
        {"fake"},
        ("fake",),
    ],
)
def test_register_refuses_reserved_or_invalid_namespaces(namespaces: Any) -> None:
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.register(
            "fake", lambda: FakeConnector(FakeBackend(), principal_namespaces=namespaces)
        )
    with pytest.raises(RegistryError):
        registry.get("fake")


def test_a_connector_granting_service_principals_is_refused_at_register() -> None:
    """Attack: a fake that would grant ``service:indexer/x`` cannot be registered."""
    backend = backend_with(["service:indexer/x"])
    registry = Registry()
    with pytest.raises(RegistryError):
        registry.register(
            "fake",
            lambda: FakeConnector(backend, principal_namespaces=frozenset({"fake", "service"})),
        )


async def test_service_principals_are_refused_even_from_a_registered_connector() -> None:
    registry, _ = registered(backend_with(["service:indexer/x"]))
    with pytest.raises(ConnectorError) as info:
        await registry.get("fake")().permissions(source(), ItemRef("a"))
    # PermissionEvidence refused the principal inside the connector; the core sees a failure.
    assert type(info.value) is ConnectorError
    assert "indexer" not in str(info.value)


@pytest.mark.parametrize("connector_type", ["", "Fake", "fa ke", "1fake", "x" * 33])
def test_invalid_connector_types_are_refused(connector_type: str) -> None:
    with pytest.raises(RegistryError):
        Registry().register(
            connector_type, lambda: FakeConnector(FakeBackend(), connector_type=connector_type)
        )


def test_a_factory_building_another_type_is_refused() -> None:
    with pytest.raises(RegistryError):
        Registry().register("web", lambda: FakeConnector(FakeBackend()))


def test_a_factory_that_changes_its_namespaces_later_is_refused() -> None:
    namespaces = [frozenset({"fake"}), frozenset({"fake", "github"})]
    registry = Registry()
    registry.register(
        "fake", lambda: FakeConnector(FakeBackend(), principal_namespaces=namespaces.pop(0))
    )
    with pytest.raises(RegistryError):
        registry.get("fake")()


def test_declared_namespaces_reads_the_connector() -> None:
    assert declared_namespaces(FakeConnector(FakeBackend())) == frozenset({"fake"})
    with pytest.raises(RegistryError):
        declared_namespaces(object())


# --- the checked connector ------------------------------------------------------------------------


async def test_a_spoofed_namespace_is_a_contract_violation_not_evidence() -> None:
    """Attack: a web connector reporting ``github:team/x``. Nothing is filtered or kept."""
    backend = backend_with(["github:team/x", "web:site/a"])
    registry, _ = registered(backend, connector_type="web", principal_namespaces=frozenset({"web"}))
    with pytest.raises(ContractViolation) as info:
        await registry.get("web")().permissions(source("web"), ItemRef("a"))
    assert "github:team/x" not in str(info.value)


async def test_public_and_own_namespaces_pass() -> None:
    registry, _ = registered(backend_with(["fake:group/r", "public"]))
    evidence = await registry.get("fake")().permissions(source(), ItemRef("a"))
    assert evidence.principal_strings() == ["fake:group/r", "public"]


async def test_permission_unknown_passes_through_unchanged() -> None:
    backend = backend_with(["fake:group/r"])
    backend.unknown.add("a")
    registry, _ = registered(backend)
    with pytest.raises(PermissionUnknown):
        await registry.get("fake")().permissions(source(), ItemRef("a"))


class Raising(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise RuntimeError(SENTINEL)


class RaisingSync(FakeConnector):
    def permissions(self, source: Source, item_ref: ItemRef) -> Any:
        raise RuntimeError(SENTINEL)


class Tampered(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = PermissionEvidence(["public"], datetime.now(UTC))
        object.__setattr__(evidence, "read_at", datetime(2026, 1, 1))
        return evidence


class SneakyPrincipal(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = PermissionEvidence(["fake:group/a"], datetime.now(UTC))
        forged = Principal("fake:group/a")
        object.__setattr__(forged, "value", "service:indexer/x")
        object.__setattr__(evidence, "principals", frozenset({forged}))
        return evidence


class WrongType(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> Any:
        return {"principals": ["public"]}


class OtherRef(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
        return await super().fetch(source, ItemRef("b"))


@pytest.mark.parametrize("cls", [Raising, RaisingSync])
async def test_a_raw_exception_becomes_a_fixed_text_connector_error(cls: type) -> None:
    registry = Registry()
    registry.register("fake", lambda: cls(backend_with(["public"])))
    with pytest.raises(ConnectorError) as info:
        await registry.get("fake")().permissions(source(), ItemRef("a"))
    assert type(info.value) is ConnectorError
    assert SENTINEL not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


@pytest.mark.parametrize("cls", [Tampered, SneakyPrincipal, WrongType])
async def test_invalid_evidence_is_a_contract_violation(cls: type) -> None:
    registry = Registry()
    registry.register("fake", lambda: cls(backend_with(["public"])))
    with pytest.raises(ContractViolation):
        await registry.get("fake")().permissions(source(), ItemRef("a"))


async def test_a_fetch_of_another_item_is_a_contract_violation() -> None:
    registry = Registry()
    registry.register("fake", lambda: OtherRef(backend_with(["public"])))
    with pytest.raises(ContractViolation):
        await registry.get("fake")().fetch(source(), ItemRef("a"))


async def test_a_source_of_another_type_is_refused() -> None:
    registry, _ = registered(backend_with(["public"]))
    connector = registry.get("fake")()
    with pytest.raises(ContractViolation):
        await connector.permissions(source("web"), ItemRef("a"))
    with pytest.raises(ContractViolation):
        await connector.changes(source("web"), None)


async def test_checked_discover_changes_and_fetch_pass_valid_results() -> None:
    registry, _ = registered(backend_with(["public"]))
    connector = registry.get("fake")()
    assert len((await connector.discover(source())).items) == 2
    assert len((await connector.changes(source(), None)).changes) == 2
    assert (await connector.fetch(source(), ItemRef("a"))).ref.external_id == "a"


# --- hardening after the M02-2 reviews --------------------------------------------------------


def test_two_types_may_not_claim_the_same_namespace() -> None:
    """Security 2: a ``web`` type declaring ``github`` could speak for GitHub's principals."""
    registry = Registry()
    registry.register(
        "github",
        lambda: FakeConnector(
            FakeBackend(), connector_type="github", principal_namespaces=frozenset({"github"})
        ),
    )
    with pytest.raises(RegistryError):
        registry.register(
            "web",
            lambda: FakeConnector(
                FakeBackend(),
                connector_type="web",
                principal_namespaces=frozenset({"web", "github"}),
            ),
        )
    assert registry.types() == frozenset({"github"})
    registry.register(
        "web",
        lambda: FakeConnector(
            FakeBackend(), connector_type="web", principal_namespaces=frozenset({"web"})
        ),
    )
    assert registry.types() == frozenset({"github", "web"})


class ForgedHash(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
        item = await super().fetch(source, item_ref)
        object.__setattr__(item, "content_hash", "0" * 64)
        return item


class InvalidAfterConstruction(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
        item = await super().fetch(source, item_ref)
        object.__setattr__(item, "canonical_url", "javascript:alert(1)")
        return item


@pytest.mark.parametrize("cls", [ForgedHash, InvalidAfterConstruction])
async def test_a_forged_or_tampered_fetch_is_a_contract_violation(cls: type) -> None:
    """Security 4: the hash is recomputed and the item rebuilt by the core, never trusted."""
    registry = Registry()
    registry.register("fake", lambda: cls(backend_with(["public"])))
    with pytest.raises(ContractViolation):
        await registry.get("fake")().fetch(source(), ItemRef("a"))


async def test_the_checked_fetch_returns_a_rebuilt_item() -> None:
    registry, _ = registered(backend_with(["public"]))
    item = await registry.get("fake")().fetch(source(), ItemRef("a"))
    assert item.content == b"alpha"


class IgnoresLimit(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
        unlimited = Source(source.id, source.connector_type, {}, no_secrets())
        return await super().fetch(unlimited, item_ref)


async def test_the_item_size_limit_is_enforced_by_the_core() -> None:
    registry = Registry()
    registry.register("fake", lambda: IgnoresLimit(backend_with(["public"])))
    small = Source(uuid4(), "fake", {}, no_secrets(), SourceLimits(max_item_bytes=3))
    with pytest.raises(ContractViolation):
        await registry.get("fake")().fetch(small, ItemRef("a"))
    exact = Source(uuid4(), "fake", {}, no_secrets(), SourceLimits(max_item_bytes=5))
    assert (await registry.get("fake")().fetch(exact, ItemRef("a"))).content == b"alpha"
