"""M04-8's behaviour over SMB (``docs/work/M04-20.md`` criterion 10): kinds and keys, the root
guard and the contract kit, against the stand-in with descriptors written over SMB. Files the
kit's scenario needs are made up front in a staging directory of the share (so each id is known)
and moved in host-side by their step; a move keeps the id and the descriptor."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Callable, Iterator

import pytest

from brain.connectors.files import FileShareConnector
from brain.connectors.files.errors import ListingFailed
from brain.core.connector_api import Change, Checkpoint, ItemRef, Source
from brain.testing.connector_contract import Scenario, Step, run_contract
from tests.connectors.files import smb_support, support
from tests.connectors.files.nt_encode import EVERYONE, deny
from tests.connectors.files.smb_nt import (
    GROUP,
    OTHER_GROUP,
    NtArea,
    nt_area,
    principal,
)

pytestmark = pytest.mark.anyio
LIMIT = 100


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"c-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.fixture
def stage(area: NtArea) -> Iterator[NtArea]:
    with nt_area(area.stand, f"s-{uuid.uuid4().hex[:12]}") as made:
        yield made


class Passes:
    """Complete passes, each from the checkpoint the one before ended with."""

    def __init__(self, src: Source) -> None:
        self.src = src
        self.checkpoint: Checkpoint | None = None

    async def run(self) -> dict[str, Change]:
        found, _, self.checkpoint = await support.full_pass(self.src, self.checkpoint)
        assert len({c.external_id for c in found}) == len(found)
        return {c.external_id: c for c in found}


def _kinds(found: dict[str, Change]) -> dict[str, str]:
    return {ext: change.kind for ext, change in found.items()}


async def test_kinds_of_a_second_pass(area: NtArea) -> None:
    area.directory("d")
    area.directory("e")
    names = ("same", "content", "rename", "move", "d/one", "gone", "swapped")
    for name in names:
        area.file(name)
    ids = {name: area.external_id(name) for name in names}
    passes = Passes(area.source())
    assert _kinds(await passes.run()) == dict.fromkeys(ids.values(), "added")
    assert await passes.run() == {}
    area.file("new")
    area.file("content", data=b"other synthetic content")
    os.rename(area.root / "rename", area.root / "renamed")
    os.rename(area.root / "move", area.root / "e" / "move")
    os.rename(area.root / "d", area.root / "d2")
    os.unlink(area.root / "gone")
    os.rename(area.root / "swapped", area.root.parent / f"{area.name}-aside")
    try:
        area.directory("swapped")
        found = await passes.run()
    finally:
        os.unlink(area.root.parent / f"{area.name}-aside")
    assert _kinds(found) == {
        area.external_id("new"): "added",
        ids["content"]: "changed",
        ids["rename"]: "renamed",
        ids["move"]: "renamed",
        ids["d/one"]: "renamed",
        ids["gone"]: "deleted",
        ids["swapped"]: "deleted",
    }
    assert await passes.run() == {}


async def _evidence(src: Source, ext: str) -> frozenset[str]:
    found = await FileShareConnector().permissions(src, ItemRef(ext))
    return frozenset(found.principal_strings())


async def test_a_descriptor_change_gives_a_new_key_for_exactly_its_files(area: NtArea) -> None:
    area.directory("d")
    for name in ("top", "d/open", "d/group", "d/other"):
        area.file(name)
    area.grant("d/group", GROUP)
    area.grant("d/other", OTHER_GROUP)
    ids = {name: area.external_id(name) for name in ("top", "d/open", "d/group", "d/other")}
    passes = Passes(area.source())
    first = await passes.run()
    area.grant("top", GROUP)
    second = await passes.run()
    assert _kinds(second) == {ids["top"]: "changed"}
    assert second[ids["top"]].change_key != first[ids["top"]].change_key
    # traverse on "d" only for GROUP: the evidence of "d/open" and "d/other" narrows, and that
    # of "d/group" stays
    area.grant("d", GROUP)
    third = await passes.run()
    assert _kinds(third) == {ids["d/open"]: "changed", ids["d/other"]: "changed"}
    me = principal(area.account)
    assert await _evidence(passes.src, ids["d/group"]) == {me, principal(GROUP)}
    assert await _evidence(passes.src, ids["d/other"]) == {me}


async def test_a_directory_closed_opened_and_closed_again(area: NtArea) -> None:
    area.directory("d")
    area.file("d/f")
    ext = area.external_id("d/f")
    passes = Passes(area.source())
    await passes.run()
    keys: list[str] = []
    for sid in (GROUP, EVERYONE, GROUP):
        area.grant("d", sid)
        found = await passes.run()
        assert _kinds(found) == {ext: "changed"}
        keys.append(found[ext].change_key)
    assert len(set(keys)) == 3  # chained: the same state again is a new key
    assert await _evidence(passes.src, ext) == {principal(area.account), principal(GROUP)}


async def test_an_emptied_share_directory_reports_no_deletion(area: NtArea) -> None:
    area.file("f")
    passes = Passes(area.source())
    await passes.run()
    os.unlink(area.root / "f")
    for call in (
        lambda: support.changes(passes.src, None, guard=False, apply=False),
        lambda: support.changes(passes.src, passes.checkpoint, guard=False, apply=False),
        lambda: support.discover(passes.src, guard=False),
    ):
        with pytest.raises(ListingFailed):
            await call()
    assert not any(i.deleted for i in support.view_of(passes.src).items().values())


STAGED = ("a.txt", "b.txt", "c.txt", "f.txt", "g.txt", "c-again.txt", "big.bin")


class World:
    """The kit's scenario over ``area``, its files staged in ``stage``."""

    def __init__(self, area: NtArea, stage: NtArea) -> None:
        self.area, self.stage = area, stage
        for name in STAGED:
            stage.file(name, data=b"x" * (2 * LIMIT) if name == "big.bin" else name.encode())
        self.ids = {name: stage.external_id(name) for name in STAGED}
        me = principal(area.account)
        self.full = area.everyone
        self.group = frozenset({me, principal(GROUP)})

    def bring(self, staged: str, rel: str) -> None:
        os.rename(self.stage.root / staged, self.area.root / rel)

    def move(self, old: str, new: str) -> None:
        os.rename(self.area.root / old, self.area.root / new)


def _steps(world: World) -> list[Step]:
    ids, area = world.ids, world.area
    live: dict[str, frozenset[str]] = {}
    big = frozenset({ids["big.bin"]})

    def step(
        name: str,
        apply: Callable[[], object],
        expect: dict[str, str],
        evidence: dict[str, frozenset[str]] | None = None,
    ) -> Step:
        for item_id, kind in expect.items():
            if kind == "deleted":
                live.pop(item_id, None)
        live.update(evidence or {})
        # ``still_gives`` reads no file over the limit (``docs/work/M12-105.md`` decision 3), so the
        # kit is told that it may answer either way for it; the core never asks for one.
        return Step(name, apply, expect, principals=dict(live), too_large=big, failing=big)

    first = ("a.txt", "b.txt", "c.txt", "f.txt", "g.txt", "big.bin")
    below = ("f.txt", "g.txt", "b.txt")

    def add() -> None:
        area.directory("d")
        area.directory("e")
        for name, rel in (("b.txt", "d/b.txt"), ("f.txt", "e/f.txt"), ("g.txt", "e/g.txt")):
            world.bring(name, rel)
        for name in ("a.txt", "c.txt", "big.bin"):
            world.bring(name, name)

    def closed(sid: str) -> Callable[[], None]:
        return lambda: area.grant("e2", sid)

    def deny_group() -> None:
        area.grant("c.txt", EVERYONE, more=[deny(OTHER_GROUP, 0x0002)])  # a write bit only

    changed_below = {ids[n]: "changed" for n in below}
    narrowed = {ids[n]: world.group for n in below}
    return [
        step(
            "add files",
            add,
            {ids[n]: "added" for n in first},
            {ids[n]: world.full for n in first},
        ),
        step(
            "change content",
            lambda: area.writer.file("c.txt", b"new content"),
            {ids["c.txt"]: "changed"},
        ),
        step("rename", lambda: world.move("a.txt", "a2.txt"), {ids["a.txt"]: "renamed"}),
        step("move", lambda: world.move("d/b.txt", "e/b.txt"), {ids["b.txt"]: "renamed"}),
        step(
            "rename a directory", lambda: world.move("e", "e2"), {ids[n]: "renamed" for n in below}
        ),
        step(
            "narrow a file",
            lambda: area.grant("c.txt", GROUP),
            {ids["c.txt"]: "changed"},
            {ids["c.txt"]: world.group},
        ),
        step(
            "a deny entry for write only",
            deny_group,
            {ids["c.txt"]: "changed"},
            {ids["c.txt"]: world.full},
        ),
        step("close a directory", closed(GROUP), changed_below, narrowed),
        step("open it", closed(EVERYONE), changed_below, {ids[n]: world.full for n in below}),
        step("close it again", closed(GROUP), changed_below, narrowed),
        step("delete a file", lambda: os.unlink(area.root / "c.txt"), {ids["c.txt"]: "deleted"}),
        step(
            "delete a directory",
            lambda: shutil.rmtree(area.root / "e2"),
            {ids[n]: "deleted" for n in below},
        ),
        step(
            "re-create a file at an old path",
            lambda: world.bring("c-again.txt", "c.txt"),
            {ids["c-again.txt"]: "added"},
            {ids["c-again.txt"]: world.full},
        ),
        step(
            "leave an item deleted",
            lambda: os.unlink(area.root / "a2.txt"),
            {ids["a.txt"]: "deleted"},
        ),
    ]


async def test_the_kit_passes_over_smb(area: NtArea, stage: NtArea) -> None:
    world = World(area, stage)
    steps = _steps(world)
    src = area.source(limit=LIMIT)
    bare = Source(src.id, "files", src.config, src.secrets, src.limits, fetcher=src.fetcher)
    given = Scenario(bare, steps, snapshot=True, title_of_path=support.title_of_path)
    report = await run_contract(FileShareConnector, given)
    assert report.steps == len(steps)
    assert report.kinds == {"added", "changed", "renamed", "deleted"}
    assert report.too_large >= 1
    assert report.left_deleted >= 1
    assert report.evidence > 0
    assert report.fetched > 0
