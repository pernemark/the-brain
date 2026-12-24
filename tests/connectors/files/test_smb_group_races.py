"""Directories that change while a group's facts are cached (``docs/work/M04-25.md`` criteria 3 to
6): no evidence and no deletion leaves a call from a directory fact that did not hold until the
group was confirmed. Races are forced at the wire (``group_seam``), descriptors written over SMB.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, checkpoint_policy, passes, smb_backend
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import Vanished, open_backend
from brain.connectors.files.smb_paths import ATTRIBUTES, DESCRIBE, LIST
from brain.connectors.files.smb_status_policy import ACCESS_DENIED
from brain.core.connector_api import Checkpoint, ItemRef, Source
from tests.connectors.files import smb_support, smb_writer, support
from tests.connectors.files.group_seam import (
    Evidence,
    Groups,
    hold_change_time,
    kinds,
    stir,
    to_sweep,
)
from tests.connectors.files.nt_encode import allow
from tests.connectors.files.smb_nt import FULL, GROUP, TRAVERSE, NtArea, nt_area, principal
from tests.connectors.files.smb_support import Wires

pytestmark = pytest.mark.anyio
Clock = pytest.mark.parametrize("held", [False, True], ids=["moving", "held"])


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"g-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    return Groups(monkeypatch, wires)


@pytest.fixture
def evidence(monkeypatch: pytest.MonkeyPatch) -> Evidence:
    return Evidence(monkeypatch)


@pytest.fixture(autouse=True)
def _no_margin(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file settled before the first pass is not read again by the next one."""
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)


async def _first(src: Source, evidence: Evidence) -> Checkpoint:
    support.settle()
    _, _, checkpoint = await support.full_pass(src, guard=False)
    support.settle()
    evidence.take()
    return checkpoint


def _narrowed(area: NtArea) -> frozenset[str]:
    return frozenset({principal(area.account), principal(GROUP)})


# Narrowed during a group (criterion 3) ------------------------------------------------------


@dataclass
class Deep:
    """``<area>/in`` is the source's root; ``directories`` holds every directory from the share
    root down, each with the files below it."""

    area: NtArea
    top: smb_writer.SmbWriter
    src: Source
    ids: dict[str, str]
    directories: list[tuple[str, set[str]]]

    def narrow(self, directory: str) -> None:
        aces = [allow(self.area.account, FULL), allow(GROUP, TRAVERSE)]
        self.top.set_dacl(directory, aces)


@pytest.fixture
def deep(area: NtArea) -> Iterator[Deep]:
    files = ("d/e/x", "d/e/y", "d/one", "d/two", "top")
    for directory in ("in", "in/d", "in/d/e"):
        area.directory(directory)
    for name in files:
        area.file(f"in/{name}")
    ids = {name: area.external_id(f"in/{name}") for name in files}
    base = area.name
    directories = [
        ("", set(files)),
        (base, set(files)),
        (f"{base}/in", set(files)),
        (f"{base}/in/d", set(files) - {"top"}),
        (f"{base}/in/d/e", {"d/e/x", "d/e/y"}),
    ]
    with smb_writer.writer(area.stand) as top:
        before = top.descriptor("")
        try:
            src = smb_support.smb_source(area.stand, f"{base}/in")
            yield Deep(area, top, src, ids, directories)
        finally:
            top.set_raw("", before)


@Clock
@pytest.mark.parametrize("depth", range(5))
async def test_a_directory_narrowed_during_the_group(
    deep: Deep, groups: Groups, evidence: Evidence, depth: int, held: bool
) -> None:
    """Every file was read but the last; all of those below the directory are reported by the
    same call, from their narrowed evidence."""
    directory, below = deep.directories[depth]
    checkpoint = await _first(deep.src, evidence)
    if held:
        hold_change_time(groups.wires)
    groups.confirmed.clear()
    groups.when("\\in\\top", DESCRIBE, lambda: deep.narrow(directory))
    batch = await support.changes(deep.src, checkpoint, guard=False)
    assert groups.confirmed == [False]
    assert kinds(batch.changes) == {deep.ids[name]: "changed" for name in below}
    read = evidence.take()
    for name in deep.ids:
        assert (read[name] == _narrowed(deep.area)) is (name in below), name
    for name in below:
        found = await FileShareConnector().permissions(deep.src, ItemRef(deep.ids[name], name))
        assert set(found.principal_strings()) == _narrowed(deep.area)
    later, _, _ = await support.full_pass(deep.src, batch.next_checkpoint, guard=False)
    assert later == []


async def test_a_directory_narrowed_after_the_confirmation(
    deep: Deep, groups: Groups, evidence: Evidence
) -> None:
    directory, below = deep.directories[3]
    checkpoint = await _first(deep.src, evidence)
    groups.confirmed.clear()
    groups.after_confirm.append(lambda: deep.narrow(directory))
    found, _, checkpoint = await support.full_pass(deep.src, checkpoint, guard=False)
    assert found == []
    assert set(groups.confirmed) == {True}
    found, _, _ = await support.full_pass(deep.src, checkpoint, guard=False)
    assert kinds(found) == {deep.ids[name]: "changed" for name in below}


# Swapped during a group (criteria 4 and 5) --------------------------------------------------


@dataclass
class Swap:
    """``wide`` (two files, open to Everyone) and ``narrow``, which takes its name and its
    files."""

    root: Path
    ids: dict[str, str]

    def swap(self) -> None:
        os.rename(self.root / "wide", self.root / "aside")
        os.rename(self.root / "narrow", self.root / "wide")
        for name in ("a", "b"):
            os.rename(self.root / "aside" / name, self.root / "wide" / name)

    def undo(self) -> None:
        for name in ("a", "b"):
            os.rename(self.root / "wide" / name, self.root / "aside" / name)
        os.rename(self.root / "wide", self.root / "narrow")
        os.rename(self.root / "aside", self.root / "wide")


@pytest.fixture
def swap(area: NtArea) -> Swap:
    area.directory("wide")
    area.directory("narrow", GROUP)
    for name in ("wide/a", "wide/b"):
        area.file(name)
    return Swap(area.root, {name: area.external_id(f"wide/{name}") for name in ("a", "b")})


def _opens(wires: Wires, end: str, access: int) -> int:
    return sum(
        1
        for name, args in wires.log()
        if name == "create" and args[1] == access and str(args[0]).endswith(end)
    )


@Clock
async def test_a_directory_swapped_for_a_narrow_one(
    area: NtArea, swap: Swap, groups: Groups, evidence: Evidence, held: bool
) -> None:
    src = area.source()
    checkpoint = await _first(src, evidence)
    if held:
        hold_change_time(groups.wires)
    groups.confirmed.clear()
    groups.when("\\wide\\b", DESCRIBE, swap.swap)
    batch = await support.changes(src, checkpoint, guard=False)
    assert groups.confirmed == [False]
    assert kinds(batch.changes) == dict.fromkeys(swap.ids.values(), "changed")
    assert evidence.take() == dict.fromkeys(("wide/a", "wide/b"), _narrowed(area))


@pytest.mark.parametrize("link", ["symbolic link", "junction"])
async def test_a_directory_swapped_for_a_link(
    area: NtArea, swap: Swap, groups: Groups, evidence: Evidence, link: str
) -> None:
    src = area.source()
    checkpoint = await _first(src, evidence)
    groups.confirmed.clear()
    wide = f"{area.name}\\wide"

    def follow(name: str, args: tuple[Any, ...]) -> tuple[Any, ...]:
        """A server that traverses the junction."""
        path = str(args[0]) if name == "create" else ""
        if path == wide or path.startswith(wide + "\\"):
            return (f"{area.name}\\aside{path[len(wide) :]}", *args[1:])
        return args

    def replaced() -> None:
        os.rename(area.root / "wide", area.root / "aside")
        if link == "symbolic link":
            os.symlink("aside", area.root / "wide")
        else:
            groups.wires.rewrites.append(follow)

    groups.when("\\wide\\b", DESCRIBE, replaced)
    walked, checkpoint = await to_sweep(src, checkpoint)
    assert walked == []
    assert groups.confirmed == [False]
    assert evidence.take() == dict.fromkeys(("wide/a", "wide/b"), None)
    found, _, _ = await support.full_pass(src, checkpoint, guard=False)
    assert kinds(found) == dict.fromkeys(swap.ids.values(), "deleted")


async def test_a_swap_undone_before_the_confirmation(
    area: NtArea, swap: Swap, groups: Groups, evidence: Evidence
) -> None:
    """Ids and descriptors are what they were; only the ``ChangeTime`` tells."""
    src = area.source()
    checkpoint = await _first(src, evidence)
    before = (smb_support.inode(area.root / "wide"), area.writer.descriptor("wide"))
    groups.confirmed.clear()
    groups.when("\\wide\\b", DESCRIBE, swap.swap)
    groups.before_confirm.append(swap.undo)
    opened = _opens(groups.wires, "\\wide\\b", DESCRIBE)
    batch = await support.changes(src, checkpoint, guard=False)
    assert before == (smb_support.inode(area.root / "wide"), area.writer.descriptor("wide"))
    assert groups.confirmed == [False]
    assert _opens(groups.wires, "\\wide\\b", DESCRIBE) == opened + 2  # done again
    assert batch.changes == ()
    assert evidence.take() == dict.fromkeys(("wide/a", "wide/b"), area.everyone)


# The sweep (criterion 6) --------------------------------------------------------------------


@dataclass
class Swept:
    root: Path
    order: list[str]  # the names of the files in ``d``, in the order the sweep checks them
    ids: dict[str, str]


@pytest.fixture
def swept(area: NtArea) -> Swept:
    names = ("a", "b", "c", "e")
    for directory in ("d", "elsewhere", "other"):
        area.directory(directory)
    for name in names:
        area.file(f"d/{name}")
        area.file(f"other/{name}")
    ids = {name: area.external_id(f"d/{name}") for name in names}
    return Swept(area.root, sorted(names, key=lambda name: ids[name]), ids)


def _move(at: Swept) -> None:
    os.rename(at.root / "d" / at.order[2], at.root / "elsewhere" / "moved")


def _delete(at: Swept) -> None:
    os.unlink(at.root / "d" / at.order[2])


def _replace(at: Swept) -> None:
    os.rename(at.root / "other" / "a", at.root / "d" / at.order[2])


def _away(at: Swept) -> None:
    os.rename(at.root / "d", at.root / "aside")


def _other(at: Swept) -> None:
    _away(at)
    os.rename(at.root / "other", at.root / "d")


@pytest.mark.parametrize(
    ("action", "every", "held"),
    [
        (_move, False, False),
        (_delete, False, False),
        (_replace, False, False),
        (_away, True, False),
        (_away, True, True),
        (_other, True, False),
        (_other, True, True),
    ],
)
async def test_what_the_sweep_deletes(
    area: NtArea,
    swept: Swept,
    groups: Groups,
    evidence: Evidence,
    action: Callable[[Swept], None],
    every: bool,
    held: bool,
) -> None:
    """While the second of four files is looked up. A directory that is not the one it was takes
    every file with it, the one looked up before included."""
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    # what the walk sees below "other" is not the point here
    view = support.view_of(src)
    for item in view.items().values():
        if item.path is not None and item.path.startswith("other/"):
            view.put(replace(item, deleted=True))
    if held:
        hold_change_time(groups.wires)
    groups.confirmed.clear()
    groups.when("\\d", LIST, lambda: action(swept), nth=2)
    batch = await support.changes(src, checkpoint, guard=False)
    assert groups.confirmed == [False]
    gone = swept.order if every else swept.order[2:3]
    assert kinds(batch.changes) == {swept.ids[name]: "deleted" for name in gone}


async def test_a_directory_renamed_away_and_back_deletes_nothing(
    area: NtArea, swept: Swept, groups: Groups, evidence: Evidence
) -> None:
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    groups.confirmed.clear()
    groups.when("\\d", LIST, lambda: _away(swept), nth=2)
    groups.before_confirm.append(lambda: os.rename(swept.root / "aside", swept.root / "d"))
    batch = await support.changes(src, checkpoint, guard=False)
    assert groups.confirmed == [False]
    assert (batch.changes, batch.complete) == ((), True)


async def test_a_directory_searched_without_its_descriptor_deletes_nothing(
    area: NtArea, swept: Swept, groups: Groups, evidence: Evidence
) -> None:
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    refused: list[str] = []

    def refuse(name: str, args: tuple[Any, ...]) -> None:
        if name == "create" and args[1] & w.READ_CONTROL and str(args[0]).endswith("\\d"):
            refused.append(args[0])
            raise w.WireStatus(ACCESS_DENIED)

    groups.wires.hooks.append(refuse)
    groups.confirmed.clear()
    batch = await support.changes(src, checkpoint, guard=False)
    assert (batch.changes, batch.complete) == ((), True)
    assert groups.confirmed == [True]
    assert refused == []  # nor is it asked for


async def test_a_look_up_whose_own_query_is_refused_deletes_nothing(
    area: NtArea, swept: Swept, groups: Groups, evidence: Evidence
) -> None:
    """The times of a directory are asked for only by a group: when the server refuses that, the
    group is done again without it."""
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))

    def refuse(name: str, args: tuple[Any, ...]) -> None:
        asked = name == "query_info" and args[1:3] == (w.INFO_FILE, w.FILE_BASIC)
        if asked and groups.phase == "group":
            raise w.WireStatus(ACCESS_DENIED)

    groups.wires.hooks.append(refuse)
    groups.confirmed.clear()
    batch = await support.changes(src, checkpoint, guard=False)
    assert (batch.changes, batch.complete) == ((), True)
    assert groups.confirmed == [False]


def _incomplete(checkpoint: Checkpoint) -> Checkpoint:
    state = checkpoint_policy.parse(checkpoint.value)
    assert state is not None
    return Checkpoint(checkpoint_policy.format_state(replace(state, incomplete=True)))


async def test_a_directory_narrowed_during_the_sweep_of_an_incomplete_pass(
    area: NtArea, swept: Swept, groups: Groups, evidence: Evidence
) -> None:
    """Its evidence reads belong to the group too (``docs/work/M04-24.md`` decision 3)."""
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    evidence.take()
    groups.confirmed.clear()
    last = f"\\d\\{swept.order[-1]}"
    groups.when(last, DESCRIBE, lambda: area.grant("d", GROUP))
    batch = await support.changes(src, _incomplete(checkpoint), guard=False)
    assert groups.confirmed == [False]
    assert kinds(batch.changes) == dict.fromkeys(swept.ids.values(), "changed")
    read = evidence.take()
    assert {read[f"d/{name}"] for name in swept.ids} == {_narrowed(area)}


async def test_a_directory_changed_between_its_look_up_and_its_descriptor(
    area: NtArea, groups: Groups, evidence: Evidence
) -> None:
    """In an incomplete pass a directory is first looked up, then read with its descriptor."""
    area.directory("d")
    area.file("d/f")
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    groups.confirmed.clear()
    groups.when("\\d", DESCRIBE, lambda: stir(area.root / "d"))
    batch = await support.changes(src, _incomplete(checkpoint), guard=False)
    assert groups.confirmed == [False]
    assert (batch.changes, batch.complete) == ((), True)


async def test_a_listing_refused_in_a_dropped_try_is_forgotten(
    area: NtArea, swept: Swept, groups: Groups, evidence: Evidence
) -> None:
    """The sweep of an incomplete pass lists ``d`` while it is renamed away, and it is back before
    the confirmation: what lies below it stays."""
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    groups.confirmed.clear()
    groups.when("\\d", ATTRIBUTES, lambda: _away(swept), nth=2)  # after its look-up
    groups.before_confirm.append(lambda: os.rename(swept.root / "aside", swept.root / "d"))
    batch = await support.changes(src, _incomplete(checkpoint), guard=False)
    assert groups.confirmed == [False]
    assert (batch.changes, batch.complete) == ((), True)


async def test_a_parent_is_listed_only_as_the_directory_it_was(
    area: NtArea, swept: Swept, groups: Groups
) -> None:
    async with open_backend(area.source()) as backend:
        await backend.begin_group()
        await backend.stat_path(("d", "a"))
        _other(swept)
        with pytest.raises(Vanished):
            await backend.stat_path(("d", "a"))
        assert await backend.end_group() is False


async def test_the_sweep_done_again_counts_its_reads_once(
    area: NtArea,
    swept: Swept,
    groups: Groups,
    evidence: Evidence,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An incomplete pass whose hash budget is three files: the page ends after the third."""
    src = area.source()
    _, checkpoint = await to_sweep(src, await _first(src, evidence))
    state = checkpoint_policy.parse(_incomplete(checkpoint).value)
    assert state is not None
    full = Checkpoint(checkpoint_policy.format_state(replace(state, since=None)))
    monkeypatch.setattr(passes, "HASH_BUDGET", 3 * len(b"synthetic"))
    everything = sorted(support.view_of(src).items())
    groups.confirmed.clear()
    groups.before_confirm.append(lambda: stir(area.root / "d"))
    groups.before_confirm.append(lambda: stir(area.root / "other"))
    groups.before_confirm.append(lambda: stir(area.root))
    batch = await support.changes(src, full, guard=False)
    assert groups.confirmed == [False]
    after = checkpoint_policy.parse(batch.next_checkpoint.value)
    assert after is not None
    assert (batch.changes, after.after) == ((), everything[2])
