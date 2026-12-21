"""``CheckedConnector`` rebuilds every result (M02-7 criterion 4) and reports oversized content as
``ItemTooLarge`` (criterion 8, amendment M02-9 4).

A connector holds the instances it returns and can alter them after construction
(``object.__setattr__``); the checked connector constructs every result again, so every rule of
``connector_values`` runs on what the core uses, and never hands on the connector's own instance.
Synthetic values only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, ClassVar
from uuid import uuid4

import pytest

from brain.core import connector_api, connector_rebuild
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    Registry,
    Source,
    SourceLimits,
)
from brain.core.secret_refs import no_secrets
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-5e1f"


def backend() -> FakeBackend:
    fake = FakeBackend()
    fake.collection("c1", "Docs")
    fake.add("a", "docs/a.md", b"alpha", principals=["public"], collection="c1")
    fake.add("b", "docs/b.md", b"bravo", principals=["public"], collection="c1")
    return fake


def checked(cls: type[FakeConnector], fake: FakeBackend | None = None) -> Any:
    registry = Registry()
    shared = fake or backend()
    registry.register("fake", lambda: cls(shared))
    return registry.get("fake")()


def limited(max_item_bytes: int) -> Source:
    return Source(uuid4(), "fake", {}, no_secrets(), SourceLimits(max_item_bytes=max_item_bytes))


# --- criterion 4: changes ------------------------------------------------------------------------


def mutating_changes(mutate: Callable[[ChangeBatch], None]) -> type[FakeConnector]:
    class Mutating(FakeConnector):
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            batch = await super().changes(source, checkpoint)
            mutate(batch)
            return batch

    return Mutating


def set_change(field: str, value: object) -> Callable[[ChangeBatch], None]:
    return lambda batch: object.__setattr__(batch.changes[0], field, value)


CHANGE_MUTATIONS: dict[str, Callable[[ChangeBatch], None]] = {
    "blank change key": set_change("change_key", " "),
    "path with ..": set_change("path", f"docs/../{CANARY}"),
    "backslash path": set_change("path", f"docs\\{CANARY}"),
    "blank collection": set_change("collection_id", ""),
    "unknown kind": set_change("kind", CANARY),
    "missing revision": set_change("source_revision", None),
    "removed field": lambda batch: object.__delattr__(batch.changes[0], "external_id"),
    "a change that is no Change": lambda batch: object.__setattr__(
        batch, "changes", (*batch.changes, CANARY)
    ),
    "changes not a sequence": lambda batch: object.__setattr__(batch, "changes", 5),
    "blank checkpoint": lambda batch: object.__setattr__(batch.next_checkpoint, "value", ""),
    "checkpoint of the wrong type": lambda batch: object.__setattr__(
        batch, "next_checkpoint", CANARY
    ),
    "complete not a bool": lambda batch: object.__setattr__(batch, "complete", CANARY),
}


@pytest.mark.parametrize("mutate", CHANGE_MUTATIONS.values(), ids=CHANGE_MUTATIONS.keys())
async def test_a_batch_altered_after_construction_is_a_contract_violation(
    mutate: Callable[[ChangeBatch], None],
) -> None:
    connector = checked(mutating_changes(mutate))
    with pytest.raises(ContractViolation) as info:
        await connector.changes(make_source(), None)
    assert str(info.value) == "changes returned an invalid batch"
    assert info.value.__suppress_context__
    assert not isinstance(info.value, ItemTooLarge)


class KeepsChanges(FakeConnector):
    returned: ClassVar[list[ChangeBatch]] = []

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        KeepsChanges.returned.append(batch)
        return batch


async def test_the_checked_batch_is_built_again() -> None:
    checked_batch = await checked(KeepsChanges).changes(make_source(), None)
    batch = checked_batch.batch  # M02-15: the valid changes; here every entry is one
    assert checked_batch.entries == tuple(batch.changes)
    own = KeepsChanges.returned[-1]
    assert batch == own
    assert batch is not own
    assert batch.next_checkpoint is not own.next_checkpoint
    assert type(batch.changes) is tuple
    for mine, theirs in zip(batch.changes, own.changes, strict=True):
        assert mine == theirs
        assert mine is not theirs


# --- criterion 4: discover -----------------------------------------------------------------------


def mutating_discovery(mutate: Callable[[Discovery], None]) -> type[FakeConnector]:
    class Mutating(FakeConnector):
        async def discover(self, source: Source) -> Discovery:
            discovery = await super().discover(source)
            mutate(discovery)
            return discovery

    return Mutating


DISCOVERY_MUTATIONS: dict[str, Callable[[Discovery], None]] = {
    "unknown collection": lambda d: object.__setattr__(d.items[0], "collection_id", CANARY),
    "duplicate item": lambda d: object.__setattr__(d, "items", (*d.items, d.items[0])),
    "nested ref path with ..": lambda d: object.__setattr__(d.items[0].ref, "path", "../x"),
    "nested ref path removed": lambda d: object.__setattr__(d.items[0].ref, "path", None),
    "nested ref blank id": lambda d: object.__setattr__(d.items[0].ref, "external_id", ""),
    "ref that is no ItemRef": lambda d: object.__setattr__(d.items[0], "ref", CANARY),
    "skipped without reason": lambda d: object.__setattr__(d.items[0], "status", "skipped"),
    "unknown status": lambda d: object.__setattr__(d.items[0], "status", CANARY),
    "blank collection id": lambda d: object.__setattr__(d.collections[0], "external_id", " "),
    "an item that is no DiscoveredItem": lambda d: object.__setattr__(
        d, "items", (*d.items, CANARY)
    ),
    "a collection that is no DiscoveredCollection": lambda d: object.__setattr__(
        d, "collections", [CANARY]
    ),
}


@pytest.mark.parametrize("mutate", DISCOVERY_MUTATIONS.values(), ids=DISCOVERY_MUTATIONS.keys())
async def test_a_discovery_altered_after_construction_is_a_contract_violation(
    mutate: Callable[[Discovery], None],
) -> None:
    connector = checked(mutating_discovery(mutate))
    with pytest.raises(ContractViolation) as info:
        await connector.discover(make_source())
    assert str(info.value) == "discover returned an invalid discovery"
    assert info.value.__suppress_context__


def test_a_discovery_with_a_duplicate_item_is_refused_on_construction() -> None:
    item = DiscoveredItem(ItemRef("a", "a.md"), None, "available")
    with pytest.raises(connector_api.InvalidValue, match="discovered twice"):
        Discovery([], [item, item])


class KeepsDiscovery(FakeConnector):
    returned: ClassVar[list[Discovery]] = []

    async def discover(self, source: Source) -> Discovery:
        discovery = await super().discover(source)
        KeepsDiscovery.returned.append(discovery)
        return discovery


async def test_the_checked_discovery_is_built_again() -> None:
    checked_discovery = await checked(KeepsDiscovery).discover(make_source())
    assert checked_discovery.refused_items == checked_discovery.refused_collections == ()
    discovery = checked_discovery.discovery  # M02-15: the valid entries; here every one
    own = KeepsDiscovery.returned[-1]
    assert discovery == own
    assert discovery is not own
    assert len(discovery.items) == 2
    for mine, theirs in zip(discovery.items, own.items, strict=True):
        assert mine == theirs
        assert mine is not theirs
        assert mine.ref is not theirs.ref
    for collection, their_collection in zip(discovery.collections, own.collections, strict=True):
        assert collection == their_collection
        assert collection is not their_collection
        assert type(collection) is DiscoveredCollection


# --- criterion 4 for fetch: the nested ref and the media type are rebuilt too ---------------------


def mutating_fetch(mutate: Callable[[FetchedItem], None]) -> type[FakeConnector]:
    class Mutating(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            item = await super().fetch(source, item_ref)
            mutate(item)
            return item

    return Mutating


FETCH_MUTATIONS: dict[str, Callable[[FetchedItem], None]] = {
    "nested ref path with ..": lambda i: object.__setattr__(i.ref, "path", f"../{CANARY}"),
    "nested ref blank revision": lambda i: object.__setattr__(i.ref, "source_revision", " "),
    "ref that is no ItemRef": lambda i: object.__setattr__(i, "ref", CANARY),
    "media type without a slash": lambda i: object.__setattr__(i, "media_type", "text"),
    "media type with a fullwidth solidus": lambda i: object.__setattr__(
        i, "media_type", "text\uff0fplain"
    ),
    "path with a drive letter": lambda i: object.__setattr__(i, "path", "C:/x"),
    "canonical url with port 0": lambda i: object.__setattr__(
        i, "canonical_url", "https://example.invalid:0/a"
    ),
    "removed field": lambda i: object.__delattr__(i, "title"),
}


@pytest.mark.parametrize("mutate", FETCH_MUTATIONS.values(), ids=FETCH_MUTATIONS.keys())
async def test_a_fetched_item_altered_after_construction_is_a_contract_violation(
    mutate: Callable[[FetchedItem], None],
) -> None:
    with pytest.raises(ContractViolation) as info:
        await checked(mutating_fetch(mutate)).fetch(make_source(), ItemRef("a"))
    assert str(info.value) == "fetch returned an invalid item"
    assert CANARY not in str(info.value)


async def test_the_checked_fetch_returns_new_instances() -> None:
    kept: list[FetchedItem] = []

    class Keeps(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            kept.append(await super().fetch(source, item_ref))
            return kept[-1]

    item = await checked(Keeps).fetch(make_source(), ItemRef("a"))
    assert item == kept[-1]
    assert item is not kept[-1]
    assert item.ref is not kept[-1].ref


# --- criterion 8 and amendment M02-9 4: ItemTooLarge ---------------------------------------------


def test_item_too_large_is_an_exported_contract_violation() -> None:
    assert issubclass(ItemTooLarge, ContractViolation)
    assert "ItemTooLarge" in connector_api.__all__


class IgnoresLimit(FakeConnector):
    """Returns the content whatever the source's limit (the fake itself refuses it)."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        return await super().fetch(make_source(), item_ref)


async def test_content_one_byte_over_the_limit_is_item_too_large() -> None:
    connector = checked(IgnoresLimit)
    with pytest.raises(ItemTooLarge) as info:
        await connector.fetch(limited(4), ItemRef("a"))  # b"alpha" is 5 bytes
    assert str(info.value) == "the item is larger than the source's item size limit"
    assert "4" not in str(info.value)
    assert "5" not in str(info.value)


async def test_content_at_the_limit_is_returned() -> None:
    item = await checked(IgnoresLimit).fetch(limited(5), ItemRef("a"))
    assert item.content == b"alpha"


class TooLargeEarly(FakeConnector):
    """Knows the size from the source and raises before reading the content."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise ItemTooLarge(f"{CANARY}: 999999 bytes")


@pytest.mark.parametrize("max_item_bytes", [1, 10_000])
async def test_a_connector_may_raise_item_too_large_itself(max_item_bytes: int) -> None:
    """Under the limit too: the connector is trusted to report its own source's size."""
    with pytest.raises(ItemTooLarge) as info:
        await checked(TooLargeEarly).fetch(limited(max_item_bytes), ItemRef("a"))
    assert type(info.value) is ItemTooLarge
    assert CANARY not in str(info.value)
    assert "999999" not in str(info.value)
    assert str(info.value) == "the item is larger than the source's item size limit"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


class ForgedHash(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(make_source(), item_ref)
        object.__setattr__(item, "content_hash", "0" * 64)
        return item


class OtherViolation(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise ContractViolation("own violation")


async def test_every_other_contract_violation_stays_as_it_is() -> None:
    with pytest.raises(ContractViolation) as forged:
        await checked(ForgedHash).fetch(limited(1), ItemRef("a"))
    assert type(forged.value) is ContractViolation
    with pytest.raises(ContractViolation) as own:
        await checked(OtherViolation).fetch(limited(1), ItemRef("a"))
    assert type(own.value) is ContractViolation
    assert str(own.value) == "own violation"


async def test_the_fake_raises_item_too_large_over_the_limit() -> None:
    """M02-5 amendment M02-10 2: the fake models a real connector, which raises ``ItemTooLarge``
    (a ``ContractViolation``); the registry hands on its own, with fixed text."""
    with pytest.raises(ItemTooLarge) as info:
        await FakeConnector(backend()).fetch(limited(4), ItemRef("a"))
    assert str(info.value) == "the item exceeds the size limit"  # the fake's own
    with pytest.raises(ItemTooLarge) as checked_info:
        await checked(FakeConnector).fetch(limited(4), ItemRef("a"))
    assert str(checked_info.value) == "the item is larger than the source's item size limit"


async def test_valid_results_pass_through() -> None:
    connector = checked(FakeConnector)
    assert [c.external_id for c in (await connector.changes(make_source(), None)).changes] == [
        "a",
        "b",
    ]
    assert len((await connector.discover(make_source())).items) == 2
    assert (await connector.fetch(make_source(), ItemRef("b"))).content == b"bravo"
    assert isinstance(Change("deleted", "a", "k"), Change)


# --- security review B1: no raw exception and no leaked context from any rebuild ----------------


class RaisingList(list[Any]):
    """A sequence whose iteration raises with a value in its text."""

    def __iter__(self) -> Any:
        raise RuntimeError(CANARY)


def assert_clean(error: BaseException) -> None:
    """No canary in the message, the repr, or anywhere on the cause and context chain."""
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__
    assert CANARY not in str(error)
    assert CANARY not in repr(error)


class SwapsEvidencePrincipals(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        object.__setattr__(evidence, "principals", RaisingList())
        return evidence


class DeletesContentHash(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        object.__delattr__(item, "content_hash")
        return item


async def call(method: str, connector: Any) -> None:
    if method == "changes":
        await connector.changes(make_source(), None)
    elif method == "discover":
        await connector.discover(make_source())
    elif method == "fetch":
        await connector.fetch(make_source(), ItemRef("a"))
    else:
        await connector.permissions(make_source(), ItemRef("a"))


SWAPPED: dict[str, tuple[str, type[FakeConnector]]] = {
    "ChangeBatch.changes": (
        "changes",
        mutating_changes(lambda b: object.__setattr__(b, "changes", RaisingList())),
    ),
    "Discovery.items": (
        "discover",
        mutating_discovery(lambda d: object.__setattr__(d, "items", RaisingList())),
    ),
    "Discovery.collections": (
        "discover",
        mutating_discovery(lambda d: object.__setattr__(d, "collections", RaisingList())),
    ),
    "PermissionEvidence.principals": ("permissions", SwapsEvidencePrincipals),
    "FetchedItem.content_hash deleted": ("fetch", DeletesContentHash),
}


@pytest.mark.parametrize(("method", "cls"), SWAPPED.values(), ids=SWAPPED.keys())
async def test_a_field_whose_own_methods_raise_is_a_clean_contract_violation(
    method: str, cls: type[FakeConnector]
) -> None:
    with pytest.raises(ContractViolation) as info:
        await call(method, checked(cls))
    assert type(info.value) is ContractViolation
    assert_clean(info.value)


def raises_runtime_error(*args: object, **kwargs: object) -> Any:
    raise RuntimeError(CANARY)


# Since round 4 a swapped field must be exactly a tuple, list or frozenset before it is iterated,
# so no connector value is known to raise anything but ValueError, TypeError or AttributeError in a
# rebuild. The guard still turns any Exception into fixed text: each rebuild is made to raise a
# RuntimeError (a stand-in for a future field or a core bug) and must give a clean violation.
INJECTED: dict[str, tuple[str, str]] = {
    "changes": ("changes", "as_tuple"),
    "discover": ("discover", "as_tuple"),
    "fetch": ("fetch", "_ref"),
    "permissions": ("permissions", "PermissionEvidence"),
}


@pytest.mark.parametrize(("method", "target"), INJECTED.values(), ids=INJECTED.keys())
async def test_any_exception_in_a_rebuild_is_a_clean_contract_violation(
    method: str, target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = checked(FakeConnector)
    monkeypatch.setattr(connector_rebuild, target, raises_runtime_error)
    with pytest.raises(ContractViolation) as info:
        await call(method, connector)
    assert type(info.value) is ContractViolation
    assert_clean(info.value)


class RaisesEverywhere(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        raise RuntimeError(CANARY)

    async def discover(self, source: Source) -> Discovery:
        raise RuntimeError(CANARY)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise RuntimeError(CANARY)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise RuntimeError(CANARY)


@pytest.mark.parametrize("method", ["changes", "discover", "fetch", "permissions"])
async def test_a_raw_exception_leaves_no_context(method: str) -> None:
    with pytest.raises(ConnectorError) as info:
        await call(method, checked(RaisesEverywhere))
    assert type(info.value) is ConnectorError
    assert str(info.value) == "the connector failed"
    assert_clean(info.value)


async def test_cancellation_passes_through_the_guard() -> None:
    class Cancelled(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await checked(Cancelled).fetch(make_source(), ItemRef("a"))


# --- security review N4: ItemTooLarge is fetch's answer only ------------------------------------


class TooLargeEverywhere(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        raise ItemTooLarge(CANARY)

    async def discover(self, source: Source) -> Discovery:
        raise ItemTooLarge(CANARY)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise ItemTooLarge(CANARY)


@pytest.mark.parametrize("method", ["changes", "discover", "permissions"])
async def test_item_too_large_outside_fetch_is_a_fixed_text_violation(method: str) -> None:
    with pytest.raises(ContractViolation) as info:
        await call(method, checked(TooLargeEverywhere))
    assert type(info.value) is ContractViolation
    assert str(info.value) == "the connector raised ItemTooLarge outside fetch"
    assert_clean(info.value)


async def test_item_too_large_from_fetch_has_no_context() -> None:
    with pytest.raises(ItemTooLarge) as info:
        await checked(TooLargeEarly).fetch(limited(10), ItemRef("a"))
    assert_clean(info.value)


# --- security review B2: kinds and statuses are exactly str --------------------------------------


class AlwaysEqual(str):
    """Compares equal to everything: would match every kind, status or id."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


def test_a_str_subclass_is_refused_for_kinds_statuses_and_ids() -> None:
    with pytest.raises(connector_api.InvalidValue):
        Change(AlwaysEqual("changed"), "a", "k", "a.md", "r1")  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        Change("added", AlwaysEqual("a"), "k", "a.md", "r1")
    with pytest.raises(connector_api.InvalidValue):
        Change("added", "a", "k", "a.md", "r1", collection_id=AlwaysEqual("c1"))
    with pytest.raises(connector_api.InvalidValue):
        DiscoveredItem(ItemRef("a", "a.md"), None, AlwaysEqual("available"))  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        DiscoveredItem(ItemRef("a", "a.md"), AlwaysEqual("c1"), "available")


SUBCLASSED: dict[str, tuple[str, type[FakeConnector]]] = {
    "Change.kind": (
        "changes",
        mutating_changes(set_change("kind", AlwaysEqual("changed"))),
    ),
    "DiscoveredItem.status": (
        "discover",
        mutating_discovery(lambda d: object.__setattr__(d.items[0], "status", AlwaysEqual("x"))),
    ),
    "FetchedItem.content_hash": (
        "fetch",
        mutating_fetch(lambda i: object.__setattr__(i, "content_hash", AlwaysEqual("0" * 64))),
    ),
    "FetchedItem.media_type": (
        "fetch",
        mutating_fetch(lambda i: object.__setattr__(i, "media_type", AlwaysEqual("text/plain"))),
    ),
}


# M02-15: a str subclass in a text field fails the one predicate (exactly str), so the entry is
# refused on its own (a refused entry, never handed on) instead of the whole result.
SUBCLASSED_TEXT: dict[str, tuple[str, type[FakeConnector]]] = {
    "Change.external_id": (
        "changes",
        mutating_changes(set_change("external_id", AlwaysEqual("a"))),
    ),
    "Change.collection_id": (
        "changes",
        mutating_changes(set_change("collection_id", AlwaysEqual("c1"))),
    ),
    "DiscoveredItem.collection_id": (
        "discover",
        mutating_discovery(
            lambda d: object.__setattr__(d.items[0], "collection_id", AlwaysEqual("c1"))
        ),
    ),
}


@pytest.mark.parametrize(("method", "cls"), SUBCLASSED_TEXT.values(), ids=SUBCLASSED_TEXT.keys())
async def test_a_str_subclass_in_a_text_field_refuses_that_entry_only(
    method: str, cls: type[FakeConnector]
) -> None:
    connector = checked(cls)
    field = next(name for name, (_, c) in SUBCLASSED_TEXT.items() if c is cls).split(".")[1]
    if method == "changes":
        batch = await connector.changes(make_source(), None)
        assert [type(c.external_id) for c in batch.changes] == [str]
        assert [r.refused for r in batch.refused] == [(field,)]
    else:
        found = await connector.discover(make_source())
        assert [type(i.collection_id) for i in found.items] == [str]
        assert [r.refused for r in found.refused_items] == [(field,)]


@pytest.mark.parametrize(("method", "cls"), SUBCLASSED.values(), ids=SUBCLASSED.keys())
async def test_a_str_subclass_set_after_construction_is_refused_by_the_rebuild(
    method: str, cls: type[FakeConnector]
) -> None:
    with pytest.raises(ContractViolation) as info:
        await call(method, checked(cls))
    assert_clean(info.value)
