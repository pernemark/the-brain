"""The contract test kit and the fake connector (M02-2 criteria 7 to 9, amendment 4).

The fake passes the kit; every deliberately broken fake fails it with the rule it breaks. A kit
that cannot fail proves nothing, so each rule is shown failing here. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    Source,
)
from brain.testing.connector_contract import (
    ContractFailure,
    Scenario,
    Step,
    run_contract,
)
from brain.testing.fake_connector import (
    FakeBackend,
    FakeConnector,
    make_source,
    revision_of,
)
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio


async def run(cls: type[FakeConnector] = FakeConnector, **kwargs: Any) -> Any:
    backend = FakeBackend()
    scenario = standard_scenario(backend, make_source(kwargs.get("connector_type", "fake")))
    return await run_contract(lambda: cls(backend, page_size=2, **kwargs), scenario)


async def fails(rule: str, cls: type[FakeConnector], match: str = "", **kwargs: Any) -> None:
    with pytest.raises(ContractFailure) as info:
        await run(cls, **kwargs)
    assert info.value.rule == rule, str(info.value)
    assert str(info.value).startswith(f"[{rule}]")
    assert match in str(info.value)


# --- criterion 8: the fake passes, and the run is not vacuous ------------------------------------


@pytest.mark.parametrize("page_size", [1, 2, 100])
async def test_the_fake_connector_passes_the_kit(page_size: int) -> None:
    backend = FakeBackend()
    report = await run_contract(
        lambda: FakeConnector(backend, page_size=page_size), standard_scenario(backend)
    )
    assert report.steps == 12  # M02-12: an item over the size limit, and one left deleted
    assert report.kinds == {"added", "changed", "renamed", "deleted"}
    assert report.changes == 20
    assert report.left_deleted >= 1
    assert report.too_large >= 1
    assert report.fetched > 10
    assert report.evidence > 5
    assert report.permission_unknown >= 3
    assert report.discovered == 12


async def test_the_fake_scripts_every_case() -> None:
    backend = FakeBackend()
    connector = FakeConnector(backend)
    source = make_source()
    scenario = standard_scenario(backend, source)
    for step in scenario.steps:
        step.apply()
    discovery = await connector.discover(source)
    assert {i.status for i in discovery.items} == {"available", "skipped"}
    assert len(discovery.collections) == 2
    with pytest.raises(PermissionUnknown):
        await connector.permissions(source, ItemRef("g"))


async def test_fake_checkpoints_are_validated() -> None:
    connector = FakeConnector(FakeBackend())
    for value in ("x", "-1", "99", "\u0661"):
        with pytest.raises(Exception, match="invalid checkpoint"):
            await connector.changes(make_source(), Checkpoint(value))


async def test_a_scenario_needs_steps() -> None:
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: FakeConnector(FakeBackend()), Scenario(make_source(), []))
    assert info.value.rule == "scenario"


async def test_async_steps_are_awaited() -> None:
    backend = FakeBackend()

    async def add() -> None:
        backend.add("a", "a.md", b"a", principals=["public"])

    report = await run_contract(
        lambda: FakeConnector(backend),
        Scenario(make_source(), [Step("add", add, expect={"a": "added"})]),
    )
    assert report.changes == 1


# --- criterion 9: broken fakes fail with the rule they break -------------------------------------


async def test_namespace_spoofing_fails() -> None:
    """A web-type fake returning ``github:team/x``."""
    backend = FakeBackend()
    scenario = Scenario(
        make_source("web"),
        [
            Step(
                "add",
                lambda: backend.add("a", "a.md", b"a", principals=["github:team/x", "web:s/1"]),
                expect={"a": "added"},
            )
        ],
    )
    with pytest.raises(ContractFailure) as info:
        await run_contract(
            lambda: FakeConnector(
                backend, connector_type="web", principal_namespaces=frozenset({"web"})
            ),
            scenario,
        )
    assert info.value.rule == "namespaces"
    assert "github:team/x" not in str(info.value)


class PublicOnError(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        try:
            return await super().permissions(source, item_ref)
        except PermissionUnknown:
            return PermissionEvidence(["public"], datetime.now(UTC))


async def test_public_on_an_evidence_error_fails() -> None:
    await fails("unknown-permission", PublicOnError)


class NaiveReadAt(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        return PermissionEvidence(evidence.principals, datetime.now())  # naive: refused


class NaiveReadAtBypassed(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        object.__setattr__(evidence, "read_at", datetime(2026, 1, 1))
        return evidence


class FutureReadAtBypassed(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        object.__setattr__(evidence, "read_at", datetime.now(UTC) + timedelta(hours=1))
        return evidence


async def test_a_naive_read_at_fails() -> None:
    await fails("evidence-valid", NaiveReadAt)
    await fails("evidence-read-at", NaiveReadAtBypassed, match="naive")


async def test_a_future_read_at_fails() -> None:
    await fails("evidence-read-at", FutureReadAtBypassed, match="future")


async def test_content_marked_trusted_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """``untrusted`` cannot be set; if the class itself were patched, the kit still catches it."""
    monkeypatch.setattr(FetchedItem, "untrusted", property(lambda self: False))
    await fails("untrusted", FakeConnector)


class SkipsAChange(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        if checkpoint is not None:  # resumes one event past the checkpoint
            skip = min(int(checkpoint.value) + 1, len(self.backend.events))
            checkpoint = Checkpoint(str(skip))
        return await super().changes(source, checkpoint)


async def test_a_checkpoint_that_skips_a_change_fails() -> None:
    await fails("changes-complete", SkipsAChange)


class FetchesAnotherRef(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        return dataclasses.replace(item, ref=ItemRef(item_ref.external_id + "-other"))


async def test_a_fetch_returning_another_items_ref_fails() -> None:
    await fails("fetch-ref", FetchesAnotherRef)


class ServesDeleted(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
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


async def test_content_for_a_deleted_item_fails() -> None:
    await fails("deleted-not-present", ServesDeleted)


class EvidenceForDeleted(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        item = self.backend.items[item_ref.external_id]
        if item.deleted:
            return PermissionEvidence(item.principals, datetime.now(UTC))
        return await super().permissions(source, item_ref)


async def test_evidence_for_a_deleted_item_fails() -> None:
    await fails("deleted-not-present", EvidenceForDeleted)


# --- amendment 4: change keys ---------------------------------------------------------------------

_calls = {"n": 0}


class UnstableKeys(FakeConnector):
    def change_of(self, event: Any) -> Change:
        _calls["n"] += 1
        return dataclasses.replace(super().change_of(event), change_key=f"call-{_calls['n']}")


class SharedKeys(FakeConnector):
    def change_of(self, event: Any) -> Change:
        return dataclasses.replace(super().change_of(event), change_key=event.external_id)


class RecreatedAsChanged(FakeConnector):
    def change_of(self, event: Any) -> Change:
        change = super().change_of(event)
        earlier = self.backend.events[: event.seq - 1]
        if change.kind == "added" and any(
            e.external_id == event.external_id and e.kind == "deleted" for e in earlier
        ):
            return dataclasses.replace(change, kind="changed")
        return change


async def test_replayed_checkpoints_must_give_the_same_keys() -> None:
    await fails("replay-keys", UnstableKeys)


async def test_two_events_on_one_item_must_not_share_a_key() -> None:
    await fails("key-unique", SharedKeys)


async def test_recreation_after_deletion_must_be_added() -> None:
    await fails("recreate-added", RecreatedAsChanged)


# --- further rules --------------------------------------------------------------------------------


class ReplayDiffers(FakeConnector):
    def change_of(self, event: Any) -> Change:
        _calls["n"] += 1
        change = super().change_of(event)
        return dataclasses.replace(change, path=f"{change.path}.{_calls['n']}")


class Stuck(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        return ChangeBatch(batch.changes, checkpoint or Checkpoint("0"), False)


class NeverCompletes(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        position = 0 if checkpoint is None else int(checkpoint.value)
        return ChangeBatch([], Checkpoint(str(position + 1)), False)


async def test_a_stuck_checkpoint_fails() -> None:
    await fails("changes-progress", Stuck, match="did not move on")


async def test_a_pass_that_never_completes_fails() -> None:
    await fails("changes-progress", NeverCompletes, match="no complete batch")


class ReusedRevision(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        return dataclasses.replace(item, source_revision="rev-1")


class ForgedHash(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        object.__setattr__(item, "content_hash", "0" * 64)
        return item


class FailsEverything(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise RuntimeError("boom")


class StaleEvidence(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        return PermissionEvidence(["fake:group/readers"], datetime.now(UTC))


class UnknownRaisedAsGeneric(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if item_ref.external_id in self.backend.unknown:
            raise KeyError("no evidence")
        return await super().permissions(source, item_ref)


class DiscoversTwice(FakeConnector):
    async def discover(self, source: Source) -> Any:
        discovery = await super().discover(source)
        return dataclasses.replace(discovery, items=[*discovery.items, discovery.items[0]])


@pytest.mark.parametrize(
    ("rule", "cls"),
    [
        ("replay-changes", ReplayDiffers),
        ("changes-progress", Stuck),
        ("revision-immutable", ReusedRevision),
        ("content-hash", ForgedHash),
        ("fetch", FailsEverything),
        ("evidence-current", StaleEvidence),
        ("evidence-valid", UnknownRaisedAsGeneric),
        ("discover", DiscoversTwice),
    ],
)
async def test_each_rule_fails_on_a_broken_fake(rule: str, cls: type[FakeConnector]) -> None:
    await fails(rule, cls)


@pytest.mark.parametrize(
    "namespaces", [frozenset({"service"}), frozenset({"fake", "user"}), {"fake"}]
)
async def test_reserved_or_invalid_declared_namespaces_fail(namespaces: Any) -> None:
    await fails("namespaces-declared", FakeConnector, principal_namespaces=namespaces)


async def test_a_fake_granting_service_principals_fails() -> None:
    backend = FakeBackend()
    scenario = Scenario(
        make_source(),
        [
            Step(
                "add",
                lambda: backend.add("a", "a.md", b"a", principals=["service:indexer/x"]),
                expect={"a": "added"},
            )
        ],
    )
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: FakeConnector(backend), scenario)
    assert info.value.rule == "evidence-valid"


# --- after the M02-2 reviews: ItemGone, vacuous runs, collections, paths, replay ----------------


class AlwaysGone(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise ItemGone("gone")

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise ItemGone("gone")


class GoneOnPermissions(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise ItemGone("gone")


async def test_item_gone_for_a_live_item_fails() -> None:
    """Reviewer blocking: ``ItemGone`` is no free pass for an item that still exists."""
    await fails("live-not-gone", AlwaysGone, match="fetch of live")
    await fails("live-not-gone", GoneOnPermissions, match="permissions of live")


async def test_item_gone_for_a_discovered_item_fails() -> None:
    backend = FakeBackend()
    scenario = Scenario(
        make_source(),
        [
            Step(
                "add",
                lambda: backend.add("s", "s.md", b"s", principals=["public"]),
                expect={"s": "added"},
            )
        ],
    )

    class GoneSecondTime(FakeConnector):
        calls = 0

        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            GoneSecondTime.calls += 1
            if GoneSecondTime.calls > 1:
                raise ItemGone("gone")
            return await super().fetch(source, item_ref)

    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: GoneSecondTime(backend), scenario)
    assert info.value.rule == "live-not-gone"


def one_step(backend: FakeBackend, **step: Any) -> Scenario:
    return Scenario(
        make_source(),
        [
            Step(
                "add",
                lambda: backend.add("a", "a.md", b"a", principals=["public"]),
                expect={"a": "added"},
                **step,
            )
        ],
    )


async def test_a_run_that_fetched_nothing_is_vacuous() -> None:
    backend = FakeBackend()
    backend.denied.add("a")
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: FakeConnector(backend), one_step(backend, denied=frozenset("a")))
    assert info.value.rule == "vacuous"


async def test_a_run_that_checked_no_evidence_is_vacuous() -> None:
    backend = FakeBackend()
    backend.unknown.add("a")
    with pytest.raises(ContractFailure) as info:
        await run_contract(
            lambda: FakeConnector(backend), one_step(backend, unknown=frozenset("a"))
        )
    assert info.value.rule == "vacuous"


class PublicOnDenied(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        try:
            return await super().permissions(source, item_ref)
        except ItemDenied:
            return PermissionEvidence(["public"], datetime.now(UTC))


async def test_public_for_a_denied_item_fails() -> None:
    await fails("denied-not-public", PublicOnDenied)


class WrongCollection(FakeConnector):
    def change_of(self, event: Any) -> Change:
        change = super().change_of(event)
        if change.kind == "deleted":
            return change
        return dataclasses.replace(change, collection_id="not-discovered")


async def test_a_change_naming_an_undiscovered_collection_fails() -> None:
    """Architect blocking 1: the collection a change names is one ``discover`` returns."""
    await fails("change-collection", WrongCollection)


async def test_the_fake_stamps_collections_on_changes() -> None:
    backend = FakeBackend()
    backend.collection("c1", "Docs")
    backend.add("a", "a.md", b"a", principals=["public"], collection="c1")
    backend.add("b", "b.md", b"b", principals=["public"])
    batch = await FakeConnector(backend).changes(make_source(), None)
    assert [c.collection_id for c in batch.changes] == ["c1", None]


class DiscoversWithoutPath(FakeConnector):
    async def discover(self, source: Source) -> Any:
        discovery = await super().discover(source)
        object.__setattr__(discovery.items[0].ref, "path", None)
        return discovery


async def test_a_discovered_item_without_a_path_fails() -> None:
    """Architect blocking 2, for a connector that bypasses the constructor."""
    await fails("discover", DiscoversWithoutPath, match="no path")


class KeysChangeLater(FakeConnector):
    def change_of(self, event: Any) -> Change:
        change = super().change_of(event)
        return dataclasses.replace(
            change, change_key=f"{change.change_key}-{len(self.backend.events)}"
        )


async def test_an_earlier_checkpoint_replayed_after_later_events_must_match() -> None:
    await fails("replay-earlier", KeysChangeLater)


# --- each remaining branch of the kit (security review 7) ---------------------------------------


class DeniesUnscripted(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise ItemDenied("denied")


class FailsUnscripted(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise ConnectorError("failed")


class FetchWrongType(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
        return {"content": b"x"}


class NoRevision(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        object.__setattr__(item, "source_revision", " ")
        return item


class EvidenceWrongType(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> Any:
        return {"principals": ["public"]}


class PlainStringPrincipal(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        object.__setattr__(evidence, "principals", frozenset({"public"}))
        return evidence


class ForgedReservedPrincipal(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        forged = Principal("fake:group/x")
        object.__setattr__(forged, "value", "service:indexer/x")
        object.__setattr__(evidence, "principals", frozenset({forged}))
        return evidence


class DeniesPermissionsUnscripted(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise ItemDenied("denied")


class DeletedButDenied(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = self.backend.items.get(item_ref.external_id)
        if item is not None and item.deleted:
            raise ItemDenied("denied")
        return await super().fetch(source, item_ref)


class SneakyClock(datetime):
    def __gt__(self, other: object) -> bool:
        return False


class SubclassReadAt(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        evidence = await super().permissions(source, item_ref)
        object.__setattr__(evidence, "read_at", SneakyClock(2999, 1, 1, tzinfo=UTC))
        return evidence


class DiscoverRaises(FakeConnector):
    async def discover(self, source: Source) -> Any:
        raise RuntimeError("boom")


class DiscoverWrongType(FakeConnector):
    async def discover(self, source: Source) -> Any:
        return []


class DiscoveredNotFetchable(FakeConnector):
    """Fetches what ``changes`` reports, but fails for every item reached through ``discover``."""

    discovering = False

    async def discover(self, source: Source) -> Any:
        self.discovering = True
        return await super().discover(source)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        if self.discovering:
            raise ConnectorError("cannot fetch")
        return await super().fetch(source, item_ref)


@pytest.mark.parametrize(
    ("rule", "cls", "match"),
    [
        ("fetch", DeniesUnscripted, "ItemDenied"),
        ("fetch", FailsUnscripted, "ConnectorError"),
        ("fetch", FetchWrongType, "no FetchedItem"),
        ("fetch-revision", NoRevision, ""),
        ("evidence-valid", EvidenceWrongType, "no PermissionEvidence"),
        ("value-type", PlainStringPrincipal, "not exactly a Principal"),  # M02-12 criterion 4
        ("namespaces", ForgedReservedPrincipal, "reserved"),
        ("evidence-valid", DeniesPermissionsUnscripted, "ItemDenied"),
        ("deleted-not-present", DeletedButDenied, "other than ItemGone"),
        ("evidence-read-at", SubclassReadAt, "naive"),
        ("discover", DiscoverRaises, "raised"),
        ("discover", DiscoverWrongType, "no Discovery"),
        ("fetch", DiscoveredNotFetchable, "ConnectorError"),
    ],
)
async def test_every_kit_branch_fails_on_its_broken_fake(
    rule: str, cls: type[FakeConnector], match: str
) -> None:
    await fails(rule, cls, match=match)
