"""The kit's ``replay-present`` rule for snapshot sources (M04-14). Synthetic data only.

A snapshot source observes only its present state, so a replay of an earlier checkpoint shows the
present, not that step's changes. ``Scenario.snapshot = True`` swaps ``replay-earlier`` for
``replay-present``; every other rule still applies.
"""

from __future__ import annotations

import copy
import dataclasses
from typing import Any

import pytest

from brain.core.connector_api import Change, ChangeBatch, Checkpoint, Source
from brain.testing import connector_contract
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, FakeEvent, make_source
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

PUBLIC = ["public"]
FINAL_EVENTS = 8  # the events the scenario below leaves in the backend


def snapshot_scenario(backend: FakeBackend, *, snapshot: Any = True) -> Scenario:
    """Adds, changes, deletes and re-adds; the last step is one event, so a replay differs."""

    def adds() -> None:
        backend.add("a", "a.md", b"alpha 1", principals=PUBLIC)
        backend.add("b", "b.md", b"bravo 1", principals=PUBLIC)

    steps = [
        Step(
            "adds",
            adds,
            expect={"a": "added", "b": "added"},
            principals={"a": frozenset(PUBLIC)},
        ),
        Step("change", lambda: backend.change("a", b"alpha 2"), expect={"a": "changed"}),
        Step("delete", lambda: backend.delete("b"), expect={"b": "deleted"}),
        Step(
            "re-add",
            lambda: backend.add("b", "b.md", b"bravo 2", principals=PUBLIC),
            expect={"b": "added"},
        ),
        Step(
            "add c",
            lambda: backend.add("c", "c.md", b"charlie", principals=PUBLIC),
            expect={"c": "added"},
        ),
        Step(
            "change b",
            lambda: backend.change("b", b"bravo 3"),
            expect={"b": "changed"},
        ),
        Step("delete c", lambda: backend.delete("c"), expect={"c": "deleted"}),
    ]
    assert FINAL_EVENTS == 2 + 1 + 1 + 1 + 1 + 1 + 1
    return Scenario(make_source(), steps, snapshot=snapshot)


class Snapshot(FakeConnector):
    """Reports the present state: from any checkpoint, each id's last event since it."""

    def _since(self, start: int) -> list[FakeEvent]:
        last: dict[str, FakeEvent] = {}
        for event in self.backend.events[start:]:
            last[event.external_id] = event
        return sorted(last.values(), key=lambda e: e.seq)

    def tamper(self, start: int, changes: list[Change]) -> list[Change]:
        return changes

    def replaying(self, start: int) -> bool:
        """After every step has run, for a checkpoint before the last step."""
        return len(self.backend.events) == FINAL_EVENTS and start < FINAL_EVENTS - 1

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._check(source)
        start = 0 if checkpoint is None else self.position(checkpoint)
        changes = [self.change_of(e) for e in self._since(start)]
        end = len(self.backend.events)
        return ChangeBatch(self.tamper(start, changes), Checkpoint(str(end)), True)


async def run(cls: type[FakeConnector], *, snapshot: Any = True) -> Any:
    backend = FakeBackend()
    return await run_contract(lambda: cls(backend), snapshot_scenario(backend, snapshot=snapshot))


async def fails(rule: str, cls: type[FakeConnector], *, snapshot: Any = True) -> ContractFailure:
    with pytest.raises(ContractFailure) as info:
        await run(cls, snapshot=snapshot)
    assert info.value.rule == rule, str(info.value)
    assert str(info.value).startswith(f"[{rule}] ")
    return info.value


# --- passing -------------------------------------------------------------------------------------


async def test_a_snapshot_connector_passes_with_the_flag() -> None:
    report = await run(Snapshot)
    assert report.changes > 0
    assert {"added", "changed", "deleted"} <= report.kinds


async def test_the_same_connector_without_the_flag_breaks_replay_earlier() -> None:
    await fails("replay-earlier", Snapshot, snapshot=False)


async def test_the_flag_defaults_to_false() -> None:
    assert Scenario(make_source(), []).snapshot is False


def test_the_rule_list_names_replay_present() -> None:
    doc = connector_contract.__doc__ or ""
    assert "``replay-present``" in doc
    assert "``snapshot = True``" in doc
    assert "takes the place of\n  ``replay-earlier``" in doc


async def test_history_keeping_fakes_still_pass_without_the_flag() -> None:
    backend = FakeBackend()
    await run_contract(lambda: FakeConnector(backend, page_size=2), standard_scenario(backend))


# --- breaking replay-present ---------------------------------------------------------------------


class Resurrects(Snapshot):
    """On replay, an item deleted in a later step comes back as ``added``."""

    def tamper(self, start: int, changes: list[Change]) -> list[Change]:
        if not self.replaying(start):
            return changes
        out = []
        for c in changes:
            if c.kind == "deleted":  # bypass the constructor: an ``added`` with no revision
                c = copy.copy(c)
                object.__setattr__(c, "kind", "added")
            out.append(c)
        return out


class OlderRevision(Snapshot):
    """On replay, an item is reported at its first revision."""

    def tamper(self, start: int, changes: list[Change]) -> list[Change]:
        if not self.replaying(start):
            return changes
        first: dict[str, str] = {}
        for event in self.backend.events:
            if event.revision is not None:
                first.setdefault(event.external_id, event.revision)
        return [
            dataclasses.replace(c, source_revision=first[c.external_id])
            if c.kind != "deleted"
            else c
            for c in changes
        ]


class InventsAnId(Snapshot):
    def tamper(self, start: int, changes: list[Change]) -> list[Change]:
        if not self.replaying(start):
            return changes
        return [*changes, Change("deleted", "ghost", "ghost-key", "ghost.md", None)]


class ReplayDiffersInPath(Snapshot):
    """Two reads of one checkpoint differ in a path."""

    reads = 0

    def tamper(self, start: int, changes: list[Change]) -> list[Change]:
        if not self.replaying(start):
            return changes
        type(self).reads += 1
        return [dataclasses.replace(c, path=f"{c.path}-{type(self).reads}") for c in changes]


class ReplayDiffersInKey(Snapshot):
    """Two reads of one checkpoint differ in a change key."""

    reads = 0

    def tamper(self, start: int, changes: list[Change]) -> list[Change]:
        if not self.replaying(start):
            return changes
        type(self).reads += 1
        return [
            dataclasses.replace(c, change_key=f"{c.change_key}-{type(self).reads}") for c in changes
        ]


@pytest.mark.parametrize(
    "cls", [Resurrects, OlderRevision, InventsAnId, ReplayDiffersInPath, ReplayDiffersInKey]
)
async def test_each_broken_snapshot_connector_raises_replay_present(
    cls: type[FakeConnector],
) -> None:
    failure = await fails("replay-present", cls)
    assert "ghost" not in str(failure)


async def test_a_replayed_deletion_of_a_reported_id_is_allowed() -> None:
    await run(Snapshot)  # "c" is replayed as deleted from every earlier checkpoint


# --- no other rule weakened ----------------------------------------------------------------------


def with_flag(backend: FakeBackend) -> Scenario:
    return dataclasses.replace(standard_scenario(backend), snapshot=True)


async def fails_flagged(rule: str, cls: type[FakeConnector]) -> None:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: cls(backend, page_size=2), with_flag(backend))
    assert info.value.rule == rule, str(info.value)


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


class DropsChanged(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        kept = [c for c in batch.changes if c.kind != "changed"]
        return dataclasses.replace(batch, changes=kept)


class ReplayDiffers(FakeConnector):
    reads = 0

    def change_of(self, event: Any) -> Change:
        type(self).reads += 1
        return dataclasses.replace(super().change_of(event), path=f"p-{type(self).reads}")


@pytest.mark.parametrize(
    ("rule", "cls"),
    [
        ("key-unique", SharedKeys),
        ("recreate-added", RecreatedAsChanged),
        ("changes-complete", DropsChanged),
        ("replay-changes", ReplayDiffers),
    ],
)
async def test_snapshot_does_not_skip_another_rule(rule: str, cls: type[FakeConnector]) -> None:
    await fails_flagged(rule, cls)


# --- the flag's type -----------------------------------------------------------------------------


@pytest.mark.parametrize("value", [1, "yes", None])
async def test_a_snapshot_flag_that_is_not_a_bool_fails(value: Any) -> None:
    failure = await fails("scenario", Snapshot, snapshot=value)
    assert "yes" not in str(failure)
