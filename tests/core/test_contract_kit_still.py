"""The kit's rules ``still-gives``, ``one-answer`` and ``fetch-live``
(``docs/work/M12-99.md`` decision 6, criterion 5). Synthetic data only.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    FetchedItem,
    ItemRef,
    RateLimited,
    Source,
)
from brain.testing.connector_contract import (
    ContractFailure,
    ContractReport,
    Scenario,
    Step,
    run_contract,
)
from brain.testing.fake_connector import (
    FakeBackend,
    FakeConnector,
    FakeConnectorWithoutStillGives,
    make_source,
    revision_of,
)
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

Refs = tuple[ItemRef, ...]


async def run(cls: type[FakeConnectorWithoutStillGives], **changes: Any) -> ContractReport:
    backend = FakeBackend()
    scenario = replace(standard_scenario(backend), **changes)
    return await run_contract(lambda: cls(backend, page_size=2), scenario)


async def fails(cls: type[FakeConnectorWithoutStillGives], rule: str, **changes: Any) -> str:
    with pytest.raises(ContractFailure) as info:
        await run(cls, **changes)
    assert info.value.rule == rule, str(info.value)
    assert info.value.__context__ is None
    return str(info.value)


def public_scenario(backend: FakeBackend, *, group: bool = False) -> Scenario:
    """A source that shows everything to everybody; with ``group``, one step names a group."""

    def adds() -> None:
        backend.add("a", "docs/a.md", b"alpha 1", principals=["public"])
        backend.add("b", "docs/b.md", b"bravo 1", principals=["public"])

    def restrict() -> None:
        backend.set_permissions("b", ["fake:group/r"])

    def change() -> None:
        backend.set_permissions("b", ["public"])
        backend.change("a", b"alpha 2")

    public = frozenset({"public"})
    steps = [
        Step("adds", adds, expect={"a": "added", "b": "added"}, principals={"a": public}),
        Step("restrict", restrict if group else lambda: None),
        Step("change", change, expect={"a": "changed"}),
        Step("delete", lambda: backend.delete("a"), expect={"a": "deleted"}),
    ]
    limit = standard_scenario(backend).rate_limit
    return Scenario(make_source(), steps, rate_limit=limit, one_answer=True)


async def one_answer(cls: type[FakeConnector], *, group: bool = False) -> ContractReport:
    backend = FakeBackend()
    return await run_contract(lambda: cls(backend), public_scenario(backend, group=group))


class Everything(FakeConnector):
    """Gives whatever is asked for."""

    async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
        self._check(source)
        return frozenset(ref.external_id for ref in refs)


async def test_the_fake_passes_with_and_without_the_call() -> None:
    with_call = await run(FakeConnector)
    assert with_call.given > 50
    assert with_call.not_given >= 3
    assert with_call.fetched_again == 0
    without = await run(FakeConnectorWithoutStillGives)
    assert (without.given, without.not_given) == (0, 0)
    assert without.fetched_again == 2  # "change" and the re-add within one step
    assert replace(with_call, given=0, not_given=0) == replace(without, fetched_again=0)


class ChangedCannotBeFetched(FakeConnectorWithoutStillGives):
    """A second ``fetch`` of an item that has changed ends in an error."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        if item_ref.source_revision not in (None, item.source_revision):
            raise ConnectorError("it has changed")
        return item


async def test_a_second_fetch_that_ends_in_an_error_is_not_counted_as_checked() -> None:
    assert (await run(ChangedCannotBeFetched)).fetched_again == 0


async def test_always_everything_without_the_declaration_is_red() -> None:
    assert "deleted or as it was before" in await fails(Everything, "still-gives")


async def test_the_declaration_holds_for_a_source_that_shows_everything_to_everybody() -> None:
    report = await one_answer(Everything)
    assert report.given > 0
    assert report.not_given == 0
    assert report.rate_limited == 4


async def test_declared_and_a_group_named_in_one_step_is_red() -> None:
    with pytest.raises(ContractFailure) as info:
        await one_answer(Everything, group=True)
    assert info.value.rule == "one-answer"
    assert "exactly public" in str(info.value)
    assert "fake:group" not in str(info.value)


async def test_declared_and_a_ref_left_out_is_red() -> None:
    with pytest.raises(ContractFailure) as info:
        await one_answer(FakeConnector)  # leaves out the deleted and the old
    assert info.value.rule == "one-answer"
    assert "not given" in str(info.value)


async def test_declared_without_the_call_is_a_malformed_scenario() -> None:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(
            lambda: FakeConnectorWithoutStillGives(backend), public_scenario(backend)
        )
    assert info.value.rule == "scenario"


async def test_nothing_given_is_red() -> None:
    class Nothing(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
            self._check(source)
            return frozenset()

    assert "is not given" in await fails(Nothing, "still-gives")


async def test_an_answer_for_the_ref_by_its_place_is_red() -> None:
    class ByPlace(FakeConnector):
        """Right in the order of the ids, and says yes to the same places in any order."""

        async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
            self._check(source)
            ordered = sorted(refs, key=lambda ref: ref.external_id)
            return frozenset(
                ref.external_id
                for ref, other in zip(refs, ordered, strict=True)
                if self._gives(other)
            )

    await fails(ByPlace, "still-gives")


async def test_a_deleted_item_given_is_red() -> None:
    class Deleted(FakeConnector):
        def _gives(self, ref: ItemRef) -> bool:
            item = self.backend.items.get(ref.external_id)
            return super()._gives(ref) or (item is not None and item.deleted)

    assert "is given" in await fails(Deleted, "still-gives")


async def test_the_revision_not_compared_is_red() -> None:
    class ByPath(FakeConnector):
        def _gives(self, ref: ItemRef) -> bool:
            item = self.backend.items.get(ref.external_id)
            return (
                item is not None
                and not item.deleted
                and ref.external_id not in (self.backend.denied)
            )

    assert "as it was before" in await fails(ByPath, "still-gives")


async def test_an_id_that_was_not_asked_for_is_red() -> None:
    class More(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
            return await super().still_gives(source, refs) | {"LEAK-CANARY"}

    message = await fails(More, "still-gives")
    assert "not asked for" in message
    assert "CANARY" not in message


async def test_an_answer_of_another_type_is_red() -> None:
    class AsList(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> Any:
            return sorted(await super().still_gives(source, refs))

    await fails(AsList, "value-type")


async def test_the_limit_turned_into_an_empty_answer_is_red() -> None:
    class Swallowing(FakeConnector):
        async def still_gives(self, source: Source, refs: Refs) -> frozenset[str]:
            try:
                return await super().still_gives(source, refs)
            except RateLimited:
                return frozenset()

    assert "did not raise RateLimited" in await fails(Swallowing, "still-gives")


class Keeping(FakeConnectorWithoutStillGives):
    """Without the call, and its ``fetch`` answers from what it kept."""

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        kept: dict[str, FetchedItem] = self.__dict__.setdefault("kept", {})
        self._check(source)
        self._readable(item_ref.external_id)
        if item_ref.external_id not in kept:
            kept[item_ref.external_id] = await super().fetch(source, item_ref)
        return kept[item_ref.external_id]


async def test_a_fetch_from_what_was_kept_is_red_without_the_call() -> None:
    assert "revision of before" in await fails(Keeping, "fetch-live")


async def test_the_path_not_compared_is_red() -> None:
    class ByRevision(FakeConnector):
        def _gives(self, ref: ItemRef) -> bool:
            item = self.backend.items.get(ref.external_id)
            return (
                item is not None
                and not item.deleted
                and ref.external_id not in self.backend.denied
                and revision_of(item.content) == ref.source_revision
            )

    assert "at another path" in await fails(ByRevision, "still-gives")
