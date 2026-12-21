"""Kit rules added or tightened by M02-7: ``collection-agree`` (criterion 1), ``discover-live``
(criterion 2) and ``evidence-current`` with ``PermissionUnknown`` (criterion 3, amendment M02-9 2).

Each broken fake fails with exactly its rule name in brackets; the M02-2 fake still passes.
Synthetic data only.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any

import pytest

from brain.core.connector_api import (
    Change,
    ContractViolation,
    DiscoveredItem,
    Discovery,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    Registry,
    Source,
)
from brain.testing import connector_contract, connector_contract_checks
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source, revision_of
from brain.testing.fake_scenario import ADMINS, standard_scenario

pytestmark = pytest.mark.anyio


async def run(cls: type[FakeConnector], scenario: Scenario | None = None, **kw: Any) -> Any:
    backend = FakeBackend() if scenario is None else kw.pop("backend")
    chosen = scenario or standard_scenario(backend)
    return await run_contract(lambda: cls(backend, page_size=2), chosen)


async def fails(rule: str, cls: type[FakeConnector], **kw: Any) -> ContractFailure:
    with pytest.raises(ContractFailure) as info:
        await run(cls, **kw)
    assert info.value.rule == rule, str(info.value)
    assert str(info.value).startswith(f"[{rule}] ")
    return info.value


@pytest.mark.parametrize("page_size", [1, 2, 100])
async def test_the_m02_2_fake_still_passes(page_size: int) -> None:
    backend = FakeBackend()
    report = await run_contract(
        lambda: FakeConnector(backend, page_size=page_size), standard_scenario(backend)
    )
    assert (report.changes, report.discovered) == (20, 12)  # M02-12 added two steps
    assert report.permission_unknown >= 3


def test_the_rule_list_names_the_new_rules() -> None:
    doc = connector_contract.__doc__ or ""
    for rule in ("``collection-agree``", "``discover-live``", "``evidence-current``"):
        assert rule in doc
    checks_doc = connector_contract_checks.__doc__ or ""
    assert "``discover-live``" in checks_doc
    assert "``live-not-gone``" in checks_doc
    assert "or that ``discover`` lists" not in checks_doc
    step_doc = Step.__doc__ or ""
    assert "``principals``" in step_doc
    assert "``unknown``" in step_doc
    assert "PermissionUnknown" in step_doc


# --- criterion 1: collection-agree ---------------------------------------------------------------


class ChangesNameAnotherCollection(FakeConnector):
    """``discover`` says ``c1``; the changes say ``c2`` (a collection ``discover`` does report)."""

    def change_of(self, event: Any) -> Change:
        change = super().change_of(event)
        if change.collection_id == "c1":
            return dataclasses.replace(change, collection_id="c2")
        return change


class DiscoverNamesAnotherCollection(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        discovery = await super().discover(source)
        items = [
            dataclasses.replace(i, collection_id="c2") if i.collection_id == "c1" else i
            for i in discovery.items
        ]
        return Discovery(discovery.collections, items)


class ChangesLeaveCollectionEmpty(FakeConnector):
    def change_of(self, event: Any) -> Change:
        return dataclasses.replace(super().change_of(event), collection_id=None)


class DiscoverLeavesCollectionEmpty(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        discovery = await super().discover(source)
        items = [dataclasses.replace(i, collection_id=None) for i in discovery.items]
        return Discovery(discovery.collections, items)


@pytest.mark.parametrize(
    "cls",
    [
        ChangesNameAnotherCollection,
        DiscoverNamesAnotherCollection,
        ChangesLeaveCollectionEmpty,
        DiscoverLeavesCollectionEmpty,
    ],
)
async def test_discover_and_changes_must_name_the_same_collection(
    cls: type[FakeConnector],
) -> None:
    failure = await fails("collection-agree", cls)
    assert "fake:" not in str(failure)


async def test_collection_agree_uses_the_last_change_that_is_not_a_deletion() -> None:
    """An item moved to another collection by a later change is judged by that change."""
    backend = FakeBackend()
    backend.collection("c1", "One")
    backend.collection("c2", "Two")

    def move() -> None:
        backend.delete("a")
        backend.add("a", "a.md", b"a2", principals=["public"], collection="c2")

    scenario = Scenario(
        make_source(),
        [
            Step(
                "add",
                lambda: backend.add("a", "a.md", b"a", principals=["public"], collection="c1"),
                expect={"a": "added"},
            ),
            Step("move", move, expect={"a": "added"}),
        ],
    )
    report = await run(FakeConnector, scenario, backend=backend)
    assert report.discovered == 1


# --- criterion 2: discover-live ------------------------------------------------------------------


def deletion_scenario(backend: FakeBackend, *, recreate: bool) -> Scenario:
    def add() -> None:
        backend.add("a", "a.md", b"a", principals=["public"])
        backend.add("b", "b.md", b"b", principals=["public"])

    steps = [
        Step("add", add, expect={"a": "added", "b": "added"}),
        Step("delete", lambda: backend.delete("b"), expect={"b": "deleted"}),
    ]
    if recreate:
        steps.append(
            Step(
                "re-create",
                lambda: backend.add("b", "b.md", b"b again", principals=["public"]),
                expect={"b": "added"},
            )
        )
    return Scenario(make_source(), steps)


class ListsDeletedAsAvailable(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        items = [
            DiscoveredItem(ItemRef(i, item.path, revision_of(item.content)), None, "available")
            for i, item in self.backend.items.items()
        ]
        return Discovery([], items)


class ListsDeletedAsSkipped(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        discovery = await super().discover(source)
        deleted = [
            DiscoveredItem(ItemRef(i, item.path), None, "skipped", "gone at the source")
            for i, item in self.backend.items.items()
            if item.deleted
        ]
        return Discovery(discovery.collections, [*discovery.items, *deleted])


@pytest.mark.parametrize("cls", [ListsDeletedAsAvailable, ListsDeletedAsSkipped])
async def test_discover_must_not_list_a_deleted_item(cls: type[FakeConnector]) -> None:
    backend = FakeBackend()
    failure = await fails(
        "discover-live", cls, scenario=deletion_scenario(backend, recreate=False), backend=backend
    )
    assert "'b'" in str(failure)


@pytest.mark.parametrize("cls", [FakeConnector, ListsDeletedAsAvailable, ListsDeletedAsSkipped])
async def test_an_item_re_created_after_its_deletion_may_be_listed(
    cls: type[FakeConnector],
) -> None:
    backend = FakeBackend()
    report = await run(cls, deletion_scenario(backend, recreate=True), backend=backend)
    assert report.discovered == 2


async def test_the_fake_passes_with_an_item_left_deleted() -> None:
    backend = FakeBackend()
    report = await run(FakeConnector, deletion_scenario(backend, recreate=False), backend=backend)
    assert report.discovered == 1


# --- criterion 3: evidence-current and PermissionUnknown -----------------------------------------


class UnknownOnRevocation(FakeConnector):
    """Raises ``PermissionUnknown`` instead of reporting the revocation of ``a`` (to admins)."""

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if self.backend.items[item_ref.external_id].principals == (ADMINS,):
            raise PermissionUnknown("cannot read")
        return await super().permissions(source, item_ref)


async def test_permission_unknown_cannot_skip_a_stated_revocation() -> None:
    failure = await fails("evidence-current", UnknownOnRevocation)
    assert "PermissionUnknown" in str(failure)
    assert ADMINS not in str(failure)


class UnknownForEverything(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise PermissionUnknown("cannot read")


async def test_permission_unknown_for_every_stated_item_fails() -> None:
    await fails("evidence-current", UnknownForEverything)


def stated_and_unknown(backend: FakeBackend) -> Scenario:
    def add() -> None:
        backend.add("a", "a.md", b"a", principals=["fake:group/x"])
        backend.add("b", "b.md", b"b", principals=["public"])
        backend.unknown.add("a")

    return Scenario(
        make_source(),
        [
            Step(
                "add",
                add,
                expect={"a": "added", "b": "added"},
                principals={"a": frozenset({"fake:group/x"}), "b": frozenset({"public"})},
                unknown=frozenset({"a"}),
            )
        ],
    )


class AnswersAnyway(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        item = self.backend.items[item_ref.external_id]
        return PermissionEvidence(item.principals, self.clock())


async def test_permission_unknown_is_still_required_where_the_step_scripts_it() -> None:
    """An id in both ``principals`` and ``unknown``: unknown wins, and is required."""
    backend = FakeBackend()
    report = await run(FakeConnector, stated_and_unknown(backend), backend=backend)
    assert report.permission_unknown == 1
    backend = FakeBackend()
    await fails(
        "unknown-permission", AnswersAnyway, scenario=stated_and_unknown(backend), backend=backend
    )


async def test_permission_unknown_for_an_unstated_item_is_still_accepted() -> None:
    """Outside ``principals`` the old behaviour holds: it is counted, not a failure."""
    backend = FakeBackend()

    def add() -> None:
        backend.add("a", "a.md", b"a", principals=["public"])
        backend.add("b", "b.md", b"b", principals=["public"])
        backend.unknown.add("a")

    scenario = Scenario(make_source(), [Step("add", add, expect={"a": "added", "b": "added"})])
    report = await run(FakeConnector, scenario, backend=backend)
    assert report.permission_unknown == 1


# --- security review B2: the kit never trusts == on a connector's objects -----------------------


class AlwaysEqual(str):
    """Equal to everything, unequal to nothing."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


class HashesAsDeleted(str):
    """Hashes and compares like ``deleted`` while printing as something else."""

    def __eq__(self, other: object) -> bool:
        return other == "deleted" or str.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self.__eq__(other)

    def __hash__(self) -> int:
        return hash("deleted")


def hides_revocation(kind: type[str]) -> type[FakeConnector]:
    """The Security Reviewer's fake: ``a``'s ``changed`` event carries a kind that matches any
    kind (so ``a`` reads as deleted), ``a`` answers ``ItemGone`` and is left out of ``discover``;
    everything else is correct. It would get past live-not-gone, evidence-current and
    unknown-permission if the kit trusted ``==``."""

    class HidesRevocation(FakeConnector):
        def change_of(self, event: Any) -> Change:
            change = super().change_of(event)
            if event.external_id == "a" and event.kind == "changed":
                object.__setattr__(change, "kind", kind("changed"))
            return change

        def hiding(self, external_id: str) -> bool:
            return external_id == "a" and any(
                e.external_id == "a" and e.kind == "changed" for e in self.backend.events
            )

        async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
            if self.hiding(item_ref.external_id):
                raise ItemGone("gone")
            return await super().fetch(source, item_ref)

        async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
            if self.hiding(item_ref.external_id):
                raise ItemGone("gone")
            return await super().permissions(source, item_ref)

        async def discover(self, source: Source) -> Discovery:
            discovery = await super().discover(source)
            items = [i for i in discovery.items if not self.hiding(i.ref.external_id)]
            return Discovery(discovery.collections, items)

    return HidesRevocation


@pytest.mark.parametrize("kind", [AlwaysEqual, HashesAsDeleted])
async def test_a_kind_that_matches_everything_fails_the_kit(kind: type[str]) -> None:
    failure = await fails("value-type", hides_revocation(kind))
    assert "change kind" in str(failure)


@pytest.mark.parametrize("kind", [AlwaysEqual, HashesAsDeleted])
async def test_the_same_fake_through_the_registry_fails_the_kit(kind: type[str]) -> None:
    backend = FakeBackend()
    registry = Registry()
    cls = hides_revocation(kind)
    registry.register("fake", lambda: cls(backend, page_size=2))
    # M02-15: a CheckedConnector returns the core's CheckedBatch, not a Connector's ChangeBatch,
    # so the kit is no longer run through the registry; the registry's own answer to the forged
    # kind is still a ContractViolation (below), and the kit's is rule value-type (above).
    for step in standard_scenario(backend).steps:
        applied = step.apply()
        if inspect.isawaitable(applied):
            await applied
    checked = registry.get("fake")()

    async def read_every_page() -> None:
        checkpoint = None
        for _ in range(len(backend.events)):  # the page holding the forged kind raises
            checkpoint = (await checked.changes(make_source(), checkpoint)).next_checkpoint

    with pytest.raises(ContractViolation):
        await read_every_page()


def setting_change(field: str, value: object) -> type[FakeConnector]:
    class Sets(FakeConnector):
        def change_of(self, event: Any) -> Change:
            change = super().change_of(event)
            object.__setattr__(change, field, value)
            return change

    return Sets


def setting_discovered(field: str, value: object) -> type[FakeConnector]:
    class Sets(FakeConnector):
        async def discover(self, source: Source) -> Discovery:
            discovery = await super().discover(source)
            object.__setattr__(discovery.items[0], field, value)
            return discovery

    return Sets


def setting_fetched(field: str, value: object) -> type[FakeConnector]:
    class Sets(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
            item = await super().fetch(source, item_ref)
            object.__setattr__(item, field, value)
            return item

    return Sets


class ChangesAsList(FakeConnector):
    async def changes(self, source: Source, checkpoint: Any) -> Any:
        batch = await super().changes(source, checkpoint)
        object.__setattr__(batch, "changes", list(batch.changes))
        return batch


class CompleteAsInt(FakeConnector):
    async def changes(self, source: Source, checkpoint: Any) -> Any:
        batch = await super().changes(source, checkpoint)
        object.__setattr__(batch, "complete", int(batch.complete))
        return batch


SUBCLASS_PROBES: dict[str, type[FakeConnector]] = {
    "Change.kind": setting_change("kind", AlwaysEqual("added")),
    "Change.external_id": setting_change("external_id", AlwaysEqual("a")),
    "Change.change_key": setting_change("change_key", AlwaysEqual("k")),
    "Change.collection_id": setting_change("collection_id", AlwaysEqual("c1")),
    "Change.path": setting_change("path", AlwaysEqual("docs/a.md")),
    "DiscoveredItem.status": setting_discovered("status", AlwaysEqual("available")),
    "DiscoveredItem.collection_id": setting_discovered("collection_id", AlwaysEqual("c1")),
    "DiscoveredItem.reason": setting_discovered("reason", AlwaysEqual("r")),
    "FetchedItem.content_hash (forged)": setting_fetched("content_hash", AlwaysEqual("0" * 64)),
    "FetchedItem.source_revision": setting_fetched("source_revision", AlwaysEqual("r")),
    "FetchedItem.media_type": setting_fetched("media_type", AlwaysEqual("text/plain")),
    "ChangeBatch.changes as a list": ChangesAsList,
    "ChangeBatch.complete as an int": CompleteAsInt,
}


@pytest.mark.parametrize("cls", SUBCLASS_PROBES.values(), ids=SUBCLASS_PROBES.keys())
async def test_a_value_of_the_wrong_exact_type_fails_with_value_type(
    cls: type[FakeConnector],
) -> None:
    await fails("value-type", cls)


class ChangesRaise(FakeConnector):
    async def changes(self, source: Source, checkpoint: Any) -> Any:
        raise RuntimeError("boom")


async def test_changes_raising_fails_with_a_named_rule() -> None:
    await fails("changes", ChangesRaise)


class SubPrincipal(Principal):
    """A ``Principal`` subclass: its own methods could answer for any principal."""


class SubclassedMember(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        members = frozenset(SubPrincipal(p.value) for p in evidence.principals)
        object.__setattr__(evidence, "principals", members)
        return evidence


async def test_a_principal_subclass_as_an_evidence_member_fails_the_kit() -> None:
    """M02-12 Agent review, surviving mutation: ``isinstance(member, Principal)`` in the kit."""
    failure = await fails("value-type", SubclassedMember)
    assert "is not exactly a Principal" in str(failure)
