"""``deleted-not-present`` accepts ``ItemDenied`` for a deleted id the step lists as ``denied``
(M04-17), and only then. Synthetic data only.

A source that reports an item ``deleted`` because the platform lost its access to it answers
``ItemDenied``, not ``ItemGone``. The listing counts for the step that reports the deletion only.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    FetchedItem,
    ItemDenied,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    PermissionUnknown,
    Source,
)
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source, revision_of

pytestmark = pytest.mark.anyio

READERS = frozenset({"fake:group/readers"})  # not public: a ``denied`` id may not be public
DENIED = frozenset({"x"})
CANARY = "canary-connector-text"


class Lost(FakeConnector):
    """A deleted item is one the platform lost access to: ``ItemDenied``, from both calls."""

    def _lost(self, external_id: str) -> bool:
        item = self.backend.items.get(external_id)
        return item is not None and item.deleted

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        if self._lost(item_ref.external_id):
            raise ItemDenied(CANARY)
        return await super().fetch(source, item_ref)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if self._lost(item_ref.external_id):
            raise ItemDenied(CANARY)
        return await super().permissions(source, item_ref)


class LostThenUnknown(Lost):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if self._lost(item_ref.external_id):
            raise PermissionUnknown(CANARY)
        return await super().permissions(source, item_ref)


class LostSnapshot(Lost):
    """Sees only the present: every pass reports every id, each deletion again."""

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._check(source)
        end = len(self.backend.events)
        last = {event.external_id: event for event in self.backend.events}
        changes = []
        for event in last.values():
            change = self.change_of(event)
            kind = change.kind if change.kind == "deleted" else "added"
            changes.append(dataclasses.replace(change, kind=kind, change_key=f"{event.seq}@{end}"))
        return ChangeBatch(changes, Checkpoint(str(end)), True)


def add(backend: FakeBackend, external_id: str) -> None:
    backend.add(external_id, f"{external_id}.md", external_id.encode(), principals=list(READERS))


def two_steps(backend: FakeBackend, denied: frozenset[str] = DENIED) -> list[Step]:
    def adds() -> None:
        add(backend, "a")
        add(backend, "x")

    return [
        Step("adds", adds, expect={"a": "added", "x": "added"}, principals={"a": READERS}),
        Step("lose x", lambda: backend.delete("x"), expect={"x": "deleted"}, denied=denied),
    ]


async def run(cls: type[FakeConnector], steps: Any = two_steps, *, snapshot: bool = False) -> Any:
    backend = FakeBackend()
    scenario = Scenario(make_source(), steps(backend), snapshot=snapshot)
    return await run_contract(lambda: cls(backend), scenario)


async def fails(cls: type[FakeConnector], match: str, steps: Any = two_steps) -> None:
    with pytest.raises(ContractFailure) as info:
        await run(cls, steps)
    assert info.value.rule == "deleted-not-present", str(info.value)
    assert str(info.value).startswith("[deleted-not-present] ")
    assert match in str(info.value)
    assert CANARY not in str(info.value)


# --- passing -------------------------------------------------------------------------------------


@pytest.mark.parametrize("cls", [Lost, LostThenUnknown])
async def test_item_denied_for_a_deleted_id_listed_as_denied_passes(
    cls: type[FakeConnector],
) -> None:
    report = await run(cls)
    assert report.left_deleted == 1


async def test_a_snapshot_re_reporting_the_deletion_passes_when_each_step_lists_it() -> None:
    def steps(backend: FakeBackend) -> list[Step]:
        again = Step(
            "add b",
            lambda: add(backend, "b"),
            expect={"b": "added", "x": "deleted"},
            denied=DENIED,
        )
        return [*two_steps(backend), again]

    report = await run(LostSnapshot, steps, snapshot=True)
    assert report.steps == 3
    assert report.left_deleted == 1


async def test_a_snapshot_step_re_reporting_the_deletion_without_listing_it_fails() -> None:
    def steps(backend: FakeBackend) -> list[Step]:
        again = Step("add b", lambda: add(backend, "b"), expect={"b": "added", "x": "deleted"})
        return [*two_steps(backend), again]

    with pytest.raises(ContractFailure) as info:
        await run(LostSnapshot, steps, snapshot=True)
    assert info.value.rule == "deleted-not-present"


# --- failing -------------------------------------------------------------------------------------


async def test_deleted_not_present_item_denied_for_an_unlisted_id() -> None:
    await fails(Lost, "other than ItemGone", lambda b: two_steps(b, denied=frozenset()))


async def test_deleted_not_present_when_listed_in_an_earlier_step_only() -> None:
    def steps(backend: FakeBackend) -> list[Step]:
        adds, lose = two_steps(backend, denied=frozenset())
        return [dataclasses.replace(adds, denied=DENIED), lose]

    await fails(Lost, "other than ItemGone", steps)


class ListedButPresent(Lost):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        if not self._lost(item_ref.external_id):
            return await super().fetch(source, item_ref)
        item = self.backend.items[item_ref.external_id]
        revision = revision_of(item.content)
        return FetchedItem(
            ItemRef(item_ref.external_id, item.path, revision),
            revision,
            item.content,
            "text/plain",
            "t",
            item.path,
            "https://example.invalid/items/x",
            None,
            datetime.now(UTC),
        )


async def test_deleted_not_present_for_a_listed_id_fetched_as_present() -> None:
    await fails(ListedButPresent, "fetched as present")


@pytest.mark.parametrize(
    "error", [ConnectorError, ItemTooLarge, PermissionUnknown, RuntimeError, ValueError]
)
async def test_deleted_not_present_for_a_listed_id_raising_another_exception(
    error: type[Exception],
) -> None:
    class Raises(Lost):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            if self._lost(item_ref.external_id):
                raise error(CANARY)
            return await super().fetch(source, item_ref)

    await fails(Raises, "other than ItemGone or ItemDenied")


class ListedWithEvidence(Lost):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if self._lost(item_ref.external_id):
            return PermissionEvidence(
                self.backend.items[item_ref.external_id].principals, datetime.now(UTC)
            )
        return await super().permissions(source, item_ref)


async def test_deleted_not_present_for_a_listed_id_that_still_has_evidence() -> None:
    await fails(ListedWithEvidence, "still has evidence")
