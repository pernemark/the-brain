"""The kit reads evidence with the ref the engine would pass (M04-19): a reported change's own
ref, a stated item's last reported ref, else the bare id. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

import pytest

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Source,
)
from brain.testing import fake_scenario
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source, revision_of

pytestmark = pytest.mark.anyio

READERS = frozenset({"fake:group/readers"})
MARKER = "marker-path-text"


class Recording(FakeConnector):
    """Records every ``permissions`` ref, in the list shared by the run's connectors."""

    def __init__(self, backend: FakeBackend, seen: list[ItemRef]) -> None:
        super().__init__(backend)
        self.seen = seen

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        self.seen.append(item_ref)
        return await super().permissions(source, item_ref)


class PathOnly(FakeConnector):
    """Resolves an item only from its path, as the Jira connector does for a comment."""

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if item_ref.path is None:
            raise PermissionUnknown("the item's path is not known")
        return await super().permissions(source, item_ref)


class PathOnlyLeaking(PathOnly):
    """Returns evidence for an item whose evidence the backend cannot read."""

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        unknown = self.backend.unknown
        self.backend.unknown = set()
        try:
            return await super().permissions(source, item_ref)
        finally:
            self.backend.unknown = unknown


class NoTombstonePath(Recording):
    """Reports a deletion as a bare tombstone at the id."""

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        changes: Sequence[Change] = [
            Change(c.kind, c.external_id, c.change_key) if c.kind == "deleted" else c
            for c in batch.changes
        ]
        return ChangeBatch(changes, batch.next_checkpoint, batch.complete)


def add(backend: FakeBackend, external_id: str, path: str) -> None:
    backend.add(external_id, path, external_id.encode(), principals=list(READERS))


async def recorded(
    steps: Sequence[Step],
    backend: FakeBackend,
    connector: type[Recording] = Recording,
) -> list[list[ItemRef]]:
    """Run the steps; the refs ``permissions`` got, split by step."""
    seen: list[ItemRef] = []
    marks: list[int] = []
    wrapped = []
    for step in steps:

        def apply(inner: Step = step) -> object:
            marks.append(len(seen))
            return inner.apply()

        wrapped.append(dataclasses.replace(step, apply=apply))
    await run_contract(lambda: connector(backend, seen), Scenario(make_source(), wrapped))
    marks.append(len(seen))
    return [seen[marks[n] : marks[n + 1]] for n in range(len(steps))]


async def test_a_reported_change_is_read_with_its_own_ref() -> None:
    backend = FakeBackend()
    reads = await recorded(
        [
            Step("add", lambda: add(backend, "a", "docs/a.md"), expect={"a": "added"}),
            Step("move", lambda: backend.rename("a", "docs/b.md"), expect={"a": "renamed"}),
        ],
        backend,
    )
    revision = revision_of(b"a")
    assert reads == [
        [ItemRef("a", "docs/a.md", revision)],
        [ItemRef("a", "docs/b.md", revision)],
    ]


@pytest.mark.parametrize(("connector", "path"), [(Recording, "docs/a.md"), (NoTombstonePath, None)])
async def test_a_deleted_change_is_read_with_the_changes_ref(
    connector: type[Recording], path: str | None
) -> None:
    backend = FakeBackend()
    reads = await recorded(
        [
            Step("add", lambda: add(backend, "a", "docs/a.md"), expect={"a": "added"}),
            Step("delete", lambda: backend.delete("a"), expect={"a": "deleted"}),
        ],
        backend,
        connector,
    )
    assert [(r.external_id, r.path, r.source_revision) for r in reads[1]] == [("a", path, None)]


async def test_a_stated_item_is_read_with_its_last_reported_ref() -> None:
    backend = FakeBackend()

    def move() -> None:
        backend.rename("a", "docs/p2.md")

    reads = await recorded(
        [
            Step("add", lambda: add(backend, "a", "docs/p1.md"), expect={"a": "added"}),
            Step("move", move, expect={"a": "renamed"}),
            Step("stated", lambda: None, principals={"a": READERS}),
        ],
        backend,
    )
    assert reads[2] == [ItemRef("a", "docs/p2.md", revision_of(b"a"))]


async def test_a_deletion_does_not_replace_the_kept_ref() -> None:
    backend = FakeBackend()
    reads = await recorded(
        [
            Step("add", lambda: add(backend, "a", "docs/a.md"), expect={"a": "added"}),
            Step("delete", lambda: backend.delete("a"), expect={"a": "deleted"}),
            Step("stated", lambda: None, unknown=frozenset({"a"})),
        ],
        backend,
        NoTombstonePath,
    )
    assert reads[2] == [ItemRef("a", "docs/a.md", revision_of(b"a"))]


async def test_an_id_never_reported_is_read_with_the_bare_id() -> None:
    backend = FakeBackend()

    def quiet() -> None:
        add(backend, "a", "docs/a.md")
        backend.add("q", "docs/q.md", b"q", principals=list(READERS))
        backend.events.pop()  # exists in the source, but no change is ever reported

    reads = await recorded(
        [Step("add", quiet, expect={"a": "added"}, principals={"q": READERS})], backend
    )
    assert [ref for ref in reads[0] if ref.external_id == "q"] == [ItemRef("q")]


async def run_standard(connector: type[FakeConnector]) -> int:
    backend = FakeBackend()
    report = await run_contract(
        lambda: connector(backend), fake_scenario.standard_scenario(backend)
    )
    return report.evidence


async def test_a_path_only_connector_passes_with_the_fake_evidence_count() -> None:
    # "permission change and revocation of public" states items it does not report.
    assert await run_standard(PathOnly) == await run_standard(FakeConnector)


def unknown_scenario(backend: FakeBackend) -> Scenario:
    steps = [
        Step("add", lambda: add(backend, "a", f"{MARKER}/a.md"), expect={"a": "added"}),
        Step("unreadable", lambda: backend.unknown.add("a"), unknown=frozenset({"a"})),
    ]
    return Scenario(make_source(), steps)


async def test_unknown_evidence_is_checked_for_a_path_only_item() -> None:
    backend = FakeBackend()
    await run_contract(lambda: PathOnly(backend), unknown_scenario(backend))  # the control
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as failed:
        await run_contract(lambda: PathOnlyLeaking(backend), unknown_scenario(backend))
    assert failed.value.rule == "unknown-permission"
    assert MARKER not in str(failed.value)


class PathNaming(FakeConnector):
    """Refuses a read with a message and a path the kit must not repeat."""

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise RuntimeError(f"cannot read {item_ref.path}")


async def test_a_failure_message_names_no_path() -> None:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as failed:
        await run_contract(lambda: PathNaming(backend), unknown_scenario(backend))
    assert MARKER not in str(failed.value)
