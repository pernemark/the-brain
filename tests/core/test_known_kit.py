"""The kit's known-items view, and its agreement with the engine's (M04-15 criteria 8 and 9).

Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    KnownItem,
    KnownItems,
    Source,
)
from brain.testing.connector_contract import ContractFailure, Scenario, Step, run_contract
from brain.testing.connector_contract_known import KitView
from brain.testing.fake_connector import (
    FakeBackend,
    FakeConnector,
    FakeEvent,
    make_source,
)
from tests.core.engine_support import HookedConnector, Rig, make_rig
from tests.core.known_support import live_ids, view_of

pytestmark = pytest.mark.anyio

PUBLIC = ["public"]


def change(
    kind: Any, ext: str, key: str, path: str | None = None, rev: str | None = None
) -> Change:
    return Change(kind, ext, key, path, rev)


async def held(view: KitView, ext: str) -> KnownItem | None:
    return (await view.lookup((ext,))).get(ext)


async def after(*changes: Change) -> KnownItem | None:
    view = KitView()
    view.apply(changes)
    return await held(view, "a")


# --- decision 5, row by row ----------------------------------------------------------------------


async def test_an_unknown_id_deleted_is_a_tombstone_at_the_path_or_the_id() -> None:
    assert await after(change("deleted", "a", "k1")) == KnownItem("a", "a", True, None, "k1")
    assert await after(change("deleted", "a", "k1", "p.txt")) == KnownItem(
        "a", "p.txt", True, None, "k1"
    )


@pytest.mark.parametrize("kind", ["added", "changed", "renamed"])
async def test_an_unknown_id_of_any_other_kind_is_live(kind: str) -> None:
    assert await after(change(kind, "a", "k1", "p", "r1")) == KnownItem("a", "p", False, "r1", "k1")


ADDED = change("added", "a", "k1", "p", "r1")


async def test_a_live_item_deleted_keeps_its_path_and_revision() -> None:
    assert await after(ADDED, change("deleted", "a", "k2", "other")) == KnownItem(
        "a", "p", True, "r1", "k2"
    )


async def test_a_deleted_item_added_is_live_again() -> None:
    found = await after(ADDED, change("deleted", "a", "k2"), change("added", "a", "k3", "q", "r3"))
    assert found == KnownItem("a", "q", False, "r3", "k3")


@pytest.mark.parametrize("kind", ["changed", "renamed", "deleted"])
async def test_a_deleted_item_ignores_any_other_kind_and_its_key(kind: str) -> None:
    path = None if kind == "deleted" else "q"
    found = await after(ADDED, change("deleted", "a", "k2"), change(kind, "a", "k3", path, "r3"))
    assert found == KnownItem("a", "p", True, "r1", "k2")


async def test_a_live_item_takes_the_reported_path_and_the_last_revision() -> None:
    found = await after(ADDED, change("renamed", "a", "k2", "q", "r1"))
    assert found == KnownItem("a", "q", False, "r1", "k2")
    found = await after(ADDED, change("changed", "a", "k2", "p", "r2"))
    assert found == KnownItem("a", "p", False, "r2", "k2")


async def test_a_replayed_key_changes_nothing() -> None:
    found = await after(ADDED, change("changed", "a", "k2", "p", "r2"), ADDED)
    assert found == KnownItem("a", "p", False, "r2", "k2")


async def test_the_kit_view_pages_live_items_in_code_point_order() -> None:
    ids = ["a", "B", "_x", "-x", "é", "ab"]
    view = KitView()
    view.apply([change("added", i, "k", "p", "r") for i in ids])
    view.apply([change("deleted", "zz", "k")])
    source = make_source()
    source = dataclasses.replace(source, known=KnownItems(source.id, view))
    assert await live_ids(source) == sorted(ids)
    assert [i.external_id for i in await source.known.live_after("B", 2)] == ["_x", "a"]


# --- the fake with the view on, under run_contract -----------------------------------------------


def scenario(
    backend: FakeBackend,
    *,
    snapshot: bool = False,
    principal: Callable[[str], str] = lambda name: name,
    before_step: Callable[[], Any] | None = None,
) -> Scenario:
    """Each step has two changes (two pages at page size 1): a deletion only the sweep finds, a
    re-creation, an item left deleted, and evidence by id for items a step did not change."""

    def add(ext: str, revision: str = "1") -> None:
        backend.add(
            ext, f"{ext}.md", f"{ext} {revision}".encode(), principals=[principal("public")]
        )

    def adds() -> None:
        add("a")
        add("b")

    def changes() -> None:
        backend.change("a", b"a 2")
        backend.rename("b", "b2.md")

    def vanish() -> None:
        backend.remove("a")
        backend.delete("b")

    def recreate() -> None:
        add("a", "3")
        add("c")

    def by_id() -> None:
        add("d")
        add("e")

    def leave_deleted() -> None:
        backend.remove("d")
        backend.change("c", b"c 2")

    async def run(apply: Callable[[], None]) -> None:
        if before_step is not None:
            await before_step()
        apply()

    def step_apply(apply: Callable[[], None]) -> Callable[[], object]:
        return lambda: run(apply)

    both = frozenset({principal("public")})
    steps = [
        ("adds", adds, {"a": "added", "b": "added"}, {}),
        ("change", changes, {"a": "changed", "b": "renamed"}, {}),
        ("vanish", vanish, {"a": "deleted", "b": "deleted"}, {}),
        ("recreate", recreate, {"a": "added", "c": "added"}, {}),
        ("by id", by_id, {"d": "added", "e": "added"}, {"a": both, "c": both}),
        ("left deleted", leave_deleted, {"d": "deleted", "c": "changed"}, {"a": both, "e": both}),
    ]
    return Scenario(
        make_source(),
        [
            Step(name, step_apply(apply), expect=expect, principals=principals)
            for name, apply, expect, principals in steps
        ],
        snapshot=snapshot,
    )


class SnapshotKnown(FakeConnector):
    """A snapshot source over the same backend (M04-14): from any checkpoint, each id's last
    event since it. A history replay shows past states, which ``replay-present`` forbids, so the
    ``snapshot=True`` run needs this shape; the sweep and the reads by id are the fake's own."""

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self._check(source)
        await self.sweep(source)
        start = 0 if checkpoint is None else self.position(checkpoint)
        last: dict[str, FakeEvent] = {e.external_id: e for e in self.backend.events[start:]}
        found = sorted(last.values(), key=lambda e: e.seq)
        page = found[: self.page_size]
        complete = len(found) <= self.page_size
        end = len(self.backend.events) if complete else page[-1].seq
        return ChangeBatch([self.change_of(e) for e in page], Checkpoint(str(end)), complete)


@pytest.mark.parametrize(
    ("cls", "snapshot"),
    [(FakeConnector, False), (SnapshotKnown, True)],
    ids=["history", "snapshot"],
)
async def test_the_fake_with_the_view_passes_the_kit(
    cls: type[FakeConnector], snapshot: bool
) -> None:
    backend = FakeBackend()
    base = scenario(backend, snapshot=snapshot)
    never = Step("never reported", lambda: None, unknown=frozenset({"z"}))
    report = await run_contract(
        lambda: cls(backend, page_size=1, use_known=True),
        dataclasses.replace(base, steps=[*base.steps, never]),
    )
    assert report.left_deleted == 2  # b and d
    assert {"added", "deleted"} <= report.kinds
    assert report.evidence > 0
    # M04-19 amendment, criterion 5a: only the never-reported id is read bare and fails closed.
    assert report.permission_unknown == 1


async def test_the_sweep_is_the_only_way_the_removed_item_is_found() -> None:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: FakeConnector(backend, page_size=1), scenario(backend))
    assert info.value.rule == "changes-complete"


class ReportsChanged(FakeConnector):
    """Reads the view and reports ``changed`` for a deleted known item once it is back."""

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        out = []
        for c in batch.changes:
            known = (await source.known.lookup([c.external_id])).get(c.external_id)
            if c.kind == "added" and known is not None and known.deleted:
                c = dataclasses.replace(c, kind="changed")
            out.append(c)
        return ChangeBatch(out, batch.next_checkpoint, batch.complete)


async def test_a_changed_for_a_deleted_known_item_fails_recreate_added() -> None:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(
            lambda: ReportsChanged(backend, page_size=1, use_known=True), scenario(backend)
        )
    assert info.value.rule == "recreate-added"


async def test_a_pages_changes_reach_the_view_only_after_its_replay() -> None:
    seen: list[tuple[str | None, list[str]]] = []

    class Spy(FakeConnector):
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            position = None if checkpoint is None else checkpoint.value
            seen.append((position, await live_ids(source)))
            return await super().changes(source, checkpoint)

    backend = FakeBackend()
    await run_contract(lambda: Spy(backend, page_size=1, use_known=True), scenario(backend))
    pages = seen[: 2 * 12]  # 6 steps of 2 pages, each read twice
    assert pages[0::2] == pages[1::2]
    assert pages[2] == ("1", ["a"])  # the next page sees the one before it


async def test_a_scenario_with_its_own_view_fails_scenario() -> None:
    backend = FakeBackend()
    built = scenario(backend)
    own = dataclasses.replace(built.source, known=KnownItems(built.source.id, KitView()))
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: FakeConnector(backend), dataclasses.replace(built, source=own))
    assert info.value.rule == "scenario"


async def test_two_sources_of_one_kit_have_views_of_their_own() -> None:
    views: dict[str, list[str]] = {}

    class Spy(FakeConnector):
        async def discover(self, source: Source) -> Any:
            views[self.backend.items["same"].path] = [
                i.path for i in await source.known.live_after(None, 10)
            ]
            return await super().discover(source)

    for path in ("first.md", "second.md"):
        backend = FakeBackend()

        def add_same(b: FakeBackend = backend, p: str = path) -> None:
            b.add("same", p, b"x", principals=PUBLIC)

        def spy(b: FakeBackend = backend) -> Spy:
            return Spy(b)

        steps = [
            Step(
                "add",
                add_same,
                expect={"same": "added"},
                principals={"same": frozenset(PUBLIC)},
            )
        ]
        await run_contract(spy, Scenario(make_source(), steps))
    assert views == {"first.md": ["first.md"], "second.md": ["second.md"]}


# --- criterion 9: the kit's view equals the engine's after the same steps -------------------------


async def test_the_kit_and_the_engine_agree_after_every_step(engine_url: str) -> None:
    kit_backend = FakeBackend()
    sources: list[Source] = []
    kit: list[dict[str, KnownItem]] = []

    class Capturing(FakeConnector):
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            sources.append(source)
            return await super().changes(source, checkpoint)

    async def capture() -> None:
        if sources:
            found = await sources[-1].known.lookup(["a", "b", "c", "d", "e"])
            kit.append(dict(found))

    class Sweeping(HookedConnector):
        def __init__(self, backend: FakeBackend, **kwargs: Any) -> None:
            super().__init__(backend, use_known=True, **kwargs)

    async with make_rig(engine_url, connector_cls=Sweeping, page_size=1) as rig:
        # The kit's run reports the principals of the rig, so the evidence digests are comparable.
        built = scenario(kit_backend, principal=rig.principal, before_step=capture)
        built = dataclasses.replace(built, steps=[*built.steps, Step("end", capture)])
        namespaces = frozenset({rig.connector_type})
        await run_contract(
            lambda: Capturing(
                kit_backend, page_size=1, use_known=True, principal_namespaces=namespaces
            ),
            built,
        )
        engine = await run_engine(rig)
    assert len(engine) == 6
    assert len(kit) == 6
    assert kit == engine
    assert any(item.evidence_digest for item in engine[-1].values())


async def run_engine(rig: Rig) -> list[dict[str, KnownItem]]:
    """The same steps on the engine: each step applied to the rig's backend, then synced."""
    built = scenario(rig.backend, principal=rig.principal)
    found = []
    for step in built.steps:
        result = step.apply()
        assert isinstance(result, Coroutine)
        await result
        await rig.sync()
        found.append(await view_of(rig))
    return found
