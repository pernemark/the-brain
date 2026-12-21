"""Kit rules added or tightened by M02-12, criteria 1 to 6.

A final step that leaves an item deleted, an early ``ItemTooLarge`` (``too-large``), an
unexpected ``deleted`` (``deleted-expected``), exact types of the fetched item's fields and of
the evidence's principals (``value-type``), named rules in place of bare errors, and no
connector-chosen text in any kit message. Each broken fake fails with exactly its rule name in
brackets; the M02-2 fake still passes. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    Principal,
    Source,
    SourceLimits,
)
from brain.testing import connector_contract
from brain.testing.connector_contract import ContractFailure, Scenario, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, FakeEvent
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

REVOCATION = "permission change and revocation of public"


async def run(cls: type[FakeConnector], page_size: int = 2) -> Any:
    backend = FakeBackend()
    return await run_contract(lambda: cls(backend, page_size=page_size), standard_scenario(backend))


async def fails(rule: str, cls: type[FakeConnector]) -> ContractFailure:
    with pytest.raises(ContractFailure) as info:
        await run(cls)
    assert info.value.rule == rule, str(info.value)
    assert str(info.value).startswith(f"[{rule}] ")
    return info.value


def assert_clean(failure: ContractFailure) -> None:
    """The rule was raised outside any ``except`` block: no cause and no context."""
    assert failure.__cause__ is None
    assert failure.__context__ is None


# --- criteria 1 and 2: the standard scenario, and the M02-2 fake still passes ---------------------


@pytest.mark.parametrize("page_size", [1, 2, 100])
async def test_the_fake_passes_and_the_run_ends_with_an_item_left_deleted(page_size: int) -> None:
    report = await run(FakeConnector, page_size)
    assert report.left_deleted >= 1
    assert report.too_large >= 1
    assert report.steps == 12


async def test_the_scenario_lists_the_oversized_item_from_its_step_on() -> None:
    scenario = standard_scenario(FakeBackend())
    names = [step.name for step in scenario.steps]
    start = names.index("an item over the size limit")
    assert names[-1] == "left deleted"
    assert scenario.steps[-1].expect == {"h1": "deleted"}
    for step in scenario.steps[start:]:
        assert step.too_large == {"z"}
        assert step.denied == {"e"}
        assert step.failing == {"f"}


class ListsDeleted(FakeConnector):
    """``discover`` keeps listing a deleted item as available."""

    async def discover(self, source: Source) -> Discovery:
        discovery = await super().discover(source)
        listed = {item.ref.external_id for item in discovery.items}
        extra = [
            DiscoveredItem(ItemRef(eid, item.path), item.collection, "available")
            for eid, item in self.backend.items.items()
            if item.deleted and eid not in listed
        ]
        return Discovery(discovery.collections, [*discovery.items, *extra])


async def test_a_discover_listing_a_deleted_item_fails_the_standard_scenario() -> None:
    # Mutation: drop the final "left deleted" step; nothing is left deleted and this passes.
    await fails("discover-live", ListsDeleted)


class ReturnsOversized(FakeConnector):
    """Returns the oversized item instead of raising ``ItemTooLarge``."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        roomy = dataclasses.replace(source, limits=SourceLimits(2**40))
        return await super().fetch(roomy, item_ref)


class OversizedAsConnectorError(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        try:
            return await super().fetch(source, item_ref)
        except ItemTooLarge:
            raise ConnectorError("failed") from None


class TooLargeUnlisted(FakeConnector):
    """Raises ``ItemTooLarge`` for an item no step lists in ``too_large`` or ``failing``."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        if item_ref.external_id == "b":
            raise ItemTooLarge("too large")
        return await super().fetch(source, item_ref)


async def test_an_oversized_item_returned_fails() -> None:
    # Mutation: accept a returned item for an id in too_large; this passes.
    await fails("too-large", ReturnsOversized)


async def test_an_oversized_item_answered_with_another_error_fails() -> None:
    await fails("too-large", OversizedAsConnectorError)


async def test_item_too_large_for_an_unlisted_item_fails() -> None:
    failure = await fails("fetch", TooLargeUnlisted)
    assert "ItemTooLarge" in str(failure)


# --- criterion 3: an unexpected deleted --------------------------------------------------------


class LiesAboutA(FakeConnector):
    """From the revocation step on, every call shows ``a`` as deleted; the backend still holds it
    (with its new evidence). Before that step every call answers truthfully."""

    def lying(self, external_id: str) -> bool:
        return external_id == "a" and any(
            event.external_id == "a" and event.kind == "deleted" for event in self.backend.events
        )

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        if self.lying(item_ref.external_id):
            raise ItemGone("gone")
        return await super().fetch(source, item_ref)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if self.lying(item_ref.external_id):
            raise ItemGone("gone")
        return await super().permissions(source, item_ref)

    async def discover(self, source: Source) -> Discovery:
        discovery = await super().discover(source)
        items = [item for item in discovery.items if not self.lying(item.ref.external_id)]
        return Discovery(discovery.collections, items)


def lying_scenario(backend: FakeBackend) -> Scenario:
    """The standard scenario; its revocation step also logs a bogus deletion of ``a``."""
    scenario = standard_scenario(backend)

    def lie(apply: Any) -> Any:
        def applied() -> None:
            apply()
            item = backend.items["a"]
            seq = len(backend.events) + 1
            backend.events.append(FakeEvent(seq, "deleted", "a", item.path, None, item.collection))

        return applied

    steps = [
        dataclasses.replace(step, apply=lie(step.apply)) if step.name == REVOCATION else step
        for step in scenario.steps
    ]
    return Scenario(scenario.source, steps)


async def test_a_bogus_deletion_on_the_revocation_step_fails() -> None:
    # Mutation: drop the rule; this fake then passes the whole kit and the test turns red.
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: LiesAboutA(backend, page_size=2), lying_scenario(backend))
    assert info.value.rule == "deleted-expected", str(info.value)
    assert REVOCATION in str(info.value)
    assert backend.items["a"].principals == ("fake:group/admins",)  # the backend still holds it


def test_the_rule_list_names_the_new_rules() -> None:
    doc = connector_contract.__doc__ or ""
    for rule in ("``deleted-expected``", "``too-large``", "``value-type``"):
        assert rule in doc


# --- criteria 4 and 5: exact types, and named rules instead of bare errors ------------------------


class Str(str):
    __slots__ = ()


class Clock(datetime):
    pass


def frozenset_subclass(values: Any) -> Any:
    class Sneaky(frozenset[Any]):
        pass

    return Sneaky(values)


def generator(values: Any) -> Iterator[Any]:
    yield from values


@dataclasses.dataclass(frozen=True)
class Lookalike:
    """Has a principal's ``value`` but is not a ``Principal``."""

    value: str


class RaisingIteration(list[Any]):
    def __iter__(self) -> Any:
        raise RuntimeError("LEAK-CANARY")


def swaps_item(name: str, value: Any = None, *, delete: bool = False) -> type[FakeConnector]:
    class Swaps(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            item = await super().fetch(source, item_ref)
            if delete:
                object.__delattr__(item, name)
            else:
                object.__setattr__(item, name, value(item) if callable(value) else value)
            return item

    return Swaps


def swaps_principals(make: Any, *, delete: bool = False) -> type[FakeConnector]:
    class Swaps(FakeConnector):
        async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
            evidence = await super().permissions(source, item_ref)
            if delete:
                object.__delattr__(evidence, "principals")
            else:
                object.__setattr__(evidence, "principals", make(evidence.principals))
            return evidence

    return Swaps


def deletes_change_field(name: str) -> type[FakeConnector]:
    class Deletes(FakeConnector):
        def change_of(self, event: FakeEvent) -> Any:
            change = super().change_of(event)
            object.__delattr__(change, name)
            return change

    return Deletes


EXACT_TYPES: dict[str, type[FakeConnector]] = {
    "title str subclass": swaps_item("title", lambda item: Str(item.title)),
    "owner str subclass": swaps_item("owner", Str("owner")),
    "canonical_url str subclass": swaps_item("canonical_url", lambda item: Str(item.canonical_url)),
    "naive fetched_at": swaps_item("fetched_at", datetime(2026, 1, 1)),
    "datetime subclass fetched_at": swaps_item("fetched_at", Clock(2026, 1, 1, tzinfo=UTC)),
    "principals as a list": swaps_principals(list),
    "principals as a set": swaps_principals(set),
    "principals as a generator": swaps_principals(generator),
    "principals as a frozenset subclass": swaps_principals(frozenset_subclass),
    "a principal str subclass": swaps_principals(lambda p: frozenset(Str(x.value) for x in p)),
    "a principal lookalike": swaps_principals(lambda p: frozenset(Lookalike(x.value) for x in p)),
}


@pytest.mark.parametrize("cls", EXACT_TYPES.values(), ids=EXACT_TYPES.keys())
async def test_a_value_of_another_type_fails_value_type(cls: type[FakeConnector]) -> None:
    # Mutation: drop each check (title, owner, canonical_url, fetched_at, the container, the
    # members); its case turns red.
    await fails("value-type", cls)


NAMED: dict[str, type[FakeConnector]] = {
    "a deleted title": swaps_item("title", delete=True),
    "a deleted canonical_url": swaps_item("canonical_url", delete=True),
    "a deleted owner": swaps_item("owner", delete=True),
    "deleted principals": swaps_principals(None, delete=True),
    "principals whose iteration raises": swaps_principals(lambda p: RaisingIteration(p)),
    "a change field with a class default, deleted": deletes_change_field("collection_id"),
    "a deleted change kind": deletes_change_field("kind"),
}


@pytest.mark.parametrize("cls", NAMED.values(), ids=NAMED.keys())
async def test_a_missing_or_unreadable_field_is_the_named_rule(cls: type[FakeConnector]) -> None:
    # Mutations: (a) no guard around the field read: a bare AttributeError; (b) no guard around
    # the iteration of the principals: a bare RuntimeError; (c) the rule raised inside the
    # except block: the __context__ assertion fails.
    failure = await fails("value-type", cls)
    assert_clean(failure)
    assert "LEAK-CANARY" not in str(failure)


async def test_principal_value_deleted_is_the_named_rule() -> None:
    def gutted(principals: Any) -> Any:
        forged = Principal("fake:group/x")
        members = frozenset({forged})  # hashed while it still has its value
        object.__delattr__(forged, "value")
        return members

    failure = await fails("value-type", swaps_principals(gutted))
    assert_clean(failure)


# --- criterion 6: no connector-chosen text in any kit message ------------------------------------

CANARY_NAME = "LEAK_CANARY_7"
CANARY_TEXT = "LEAK-CANARY-7"


def canary(base: type[Exception] = Exception) -> Exception:
    made: Exception = type(CANARY_NAME, (base,), {})(CANARY_TEXT)
    return made


class CanaryChanges(FakeConnector):
    async def changes(self, source: Source, checkpoint: Any) -> Any:
        raise canary()


class CanaryDiscover(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        raise canary()


class CanaryDeletedFetch(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = self.backend.items.get(item_ref.external_id)
        if item is not None and item.deleted:
            raise canary()
        return await super().fetch(source, item_ref)


class CanaryConnectorErrorFetch(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise canary(ConnectorError)


class CanaryPlainFetch(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise canary()


class CanaryPermissions(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise canary()


CANARIES: dict[str, tuple[str, type[FakeConnector]]] = {
    "changes": ("changes", CanaryChanges),
    "discover": ("discover", CanaryDiscover),
    "fetch of a deleted item": ("deleted-not-present", CanaryDeletedFetch),
    "fetch, a ConnectorError subclass": ("fetch", CanaryConnectorErrorFetch),
    "fetch, a plain exception": ("fetch", CanaryPlainFetch),
    "permissions": ("evidence-valid", CanaryPermissions),
}


@pytest.mark.parametrize(("rule", "cls"), CANARIES.values(), ids=CANARIES.keys())
async def test_no_message_holds_connector_chosen_text(rule: str, cls: type[FakeConnector]) -> None:
    # Mutation: restore type(error).__name__ in any one place; its case turns red.
    failure = await fails(rule, cls)
    for text in (str(failure), repr(failure)):
        assert CANARY_NAME not in text
        assert CANARY_TEXT not in text


class ReportsForeignId(FakeConnector):
    """Reports an item the scenario never names, with a canary as its id, then lists it deleted."""

    async def changes(self, source: Source, checkpoint: Any) -> Any:
        if not any(e.external_id == CANARY_TEXT for e in self.backend.events):
            self.backend.add(CANARY_TEXT, "x/canary.md", b"canary", principals=["public"])
            self.backend.items[CANARY_TEXT].deleted = True
            seq = len(self.backend.events) + 1
            self.backend.events.append(
                FakeEvent(seq, "deleted", CANARY_TEXT, "x/canary.md", None, None)
            )
        return await super().changes(source, checkpoint)


async def test_an_external_id_the_scenario_does_not_name_is_not_quoted() -> None:
    failure = await fails("deleted-expected", ReportsForeignId)
    assert CANARY_TEXT not in str(failure)
    assert "an item the scenario does not name" in str(failure)
