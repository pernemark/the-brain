"""Kit rules added or tightened by M02-7: ``collection-agree`` (criterion 1), ``discover-live``
(criterion 2) and ``evidence-current`` with ``PermissionUnknown`` (criterion 3, amendment M02-9 2).

Each broken fake fails with exactly its rule name in brackets; the M02-2 fake still passes.
Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from brain.core.connector_api import (
    Change,
    DiscoveredItem,
    Discovery,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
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
    assert (report.changes, report.discovered) == (18, 12)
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
