"""What changes while ``permissions_of`` reads a group over SMB (``docs/work/M12-73.md`` criteria 3
to 6): an answer rests only on directories that were as they were read until the group was
confirmed, nothing of a try that was not confirmed is used, and each file has the time before its
own read. Races are forced at the wire (``group_seam``), descriptors written over SMB.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector
from brain.connectors.files.smb_paths import DESCRIBE
from brain.core.connector_api import ItemRef
from tests.connectors.files import smb_support, support
from tests.connectors.files.evidence_support import (
    RequestClock,
    alone,
    outcome,
    times,
    together,
)
from tests.connectors.files.group_seam import GROUP as IN_GROUP
from tests.connectors.files.group_seam import Groups, hold_change_time, stir
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area, principal
from tests.connectors.files.smb_support import Wires
from tests.connectors.files.test_smb_group_races import Deep, Swap, deep, swap

__all__ = ["deep", "swap"]  # fixtures
pytestmark = pytest.mark.anyio
Clock = pytest.mark.parametrize("held", [False, True], ids=["moving", "held"])
LAST = "\\d\\e\\y"  # of ``deep``: files are read by directory


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"e-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    return Groups(monkeypatch, wires)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> RequestClock:
    return RequestClock(monkeypatch, wires)


def _refs(ids: dict[str, str], below: str = "") -> tuple[ItemRef, ...]:
    return tuple(ItemRef(ext, below + name) for name, ext in ids.items())


def _narrowed(area: NtArea) -> frozenset[str]:
    return frozenset({principal(area.account), principal(GROUP)})


# Narrowed or swapped during the group (criterion 3) -----------------------------------------


@Clock
@pytest.mark.parametrize("depth", range(5))
async def test_a_directory_narrowed_during_the_group(
    deep: Deep, groups: Groups, depth: int, held: bool
) -> None:
    """After every file but the last was read: from the share root down to their own directory."""
    directory, below = deep.directories[depth]
    refs = _refs(deep.ids)
    before = await together(deep.src, refs)
    assert _narrowed(deep.area) not in before.values()
    if held:
        hold_change_time(groups.wires)
    groups.confirmed.clear()
    groups.when(LAST, DESCRIBE, lambda: deep.narrow(directory))
    found = await together(deep.src, refs)
    assert groups.confirmed == [False]
    for name, ext in deep.ids.items():
        assert found[ext] == (_narrowed(deep.area) if name in below else before[ext]), name
    assert found == await alone(deep.src, refs)


async def test_a_directory_narrowed_after_the_confirmation(deep: Deep, groups: Groups) -> None:
    """The next call reads it."""
    refs = _refs(deep.ids)
    directory, below = deep.directories[3]
    groups.after_confirm.append(lambda: deep.narrow(directory))
    assert _narrowed(deep.area) not in (await together(deep.src, refs)).values()
    found = await together(deep.src, refs)
    assert groups.confirmed == [True, True]
    narrowed = {deep.ids[name] for name in below}
    assert {ext for ext, value in found.items() if value == _narrowed(deep.area)} == narrowed


@Clock
async def test_a_directory_swapped_for_a_narrow_one(
    area: NtArea, swap: Swap, groups: Groups, held: bool
) -> None:
    if held:
        hold_change_time(groups.wires)
    groups.when("\\wide\\b", DESCRIBE, swap.swap)
    found = await together(area.source(), _refs(swap.ids, "wide/"))
    assert groups.confirmed == [False]
    assert found == dict.fromkeys(swap.ids.values(), _narrowed(area))


@pytest.mark.parametrize("link", ["symbolic link", "junction"])
async def test_a_directory_swapped_for_a_link(
    area: NtArea, swap: Swap, groups: Groups, link: str
) -> None:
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
    found = await together(area.source(), _refs(swap.ids, "wide/"))
    assert groups.confirmed == [False]
    assert found == dict.fromkeys(swap.ids.values(), "unknown")


async def test_a_swap_undone_before_the_confirmation(
    area: NtArea, swap: Swap, groups: Groups, clock: RequestClock
) -> None:
    """Ids and descriptors are what they were; only the ``ChangeTime`` tells."""
    area.grant("narrow")  # to the account alone
    groups.when("\\wide\\b", DESCRIBE, swap.swap)
    groups.before_confirm.append(swap.undo)
    tried: list[int] = []
    groups.after_confirm.append(lambda: tried.append(groups.wires.total()))
    batch = await FileShareConnector().permissions_of(area.source(), _refs(swap.ids, "wide/"))
    assert groups.confirmed == [False]
    assert {outcome(answer) for answer in batch.answers} == {area.everyone}
    assert min(clock.at(read_at) for read_at in times(batch).values()) == tried[0]


# Nothing of the first try (criterion 4) -----------------------------------------------------


async def test_only_the_second_try_counts(
    area: NtArea, groups: Groups, clock: RequestClock
) -> None:
    """``first`` can be read only in the first try, ``second`` only in the second, ``narrowed`` in
    both, with other rights."""
    area.directory("d")
    for name in ("d/first", "d/narrowed", "d/second", "d/same"):
        area.file(name)
    ids = {name: area.external_id(name) for name in ("d/first", "d/narrowed", "d/second", "d/same")}
    os.rename(area.root / "d" / "second", area.root / "aside")
    tried: list[int] = []

    def between() -> None:
        os.unlink(area.root / "d" / "first")
        os.rename(area.root / "aside", area.root / "d" / "second")
        area.grant("d/narrowed", GROUP)
        tried.append(groups.wires.total())

    groups.before_confirm.append(between)
    batch = await FileShareConnector().permissions_of(area.source(), _refs(ids))
    assert groups.confirmed == [False]
    assert {answer.external_id: outcome(answer) for answer in batch.answers} == {
        ids["d/first"]: "unknown",
        ids["d/narrowed"]: _narrowed(area),
        ids["d/second"]: area.everyone,
        ids["d/same"]: area.everyone,
    }
    read_at = times(batch)
    assert len(read_at) == 3
    assert all(clock.at(found) >= tried[0] for found in read_at.values())


# Its own time (criterion 5) -----------------------------------------------------------------


class Files:
    """How many requests were made before and after those for each file, from the wire: a file's
    requests end with the CLOSE of its own handle, and outside a group with its re-check."""

    def __init__(self, wires: Wires) -> None:
        self.closed: list[int] = []
        self._open: set[bytes] = set()
        self.wires = wires
        wires.afters.append(self._after)

    def _after(self, name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "create":
            self._open.discard(result.file_id)
            if not result.attributes & 0x10:  # no directory
                self._open.add(result.file_id)
        elif name == "close" and args[0] in self._open:
            self._open.discard(args[0])
            self.closed.append(self.wires.total())
        return result


@pytest.mark.parametrize("busy", [False, True], ids=["first try", "second try"])
async def test_each_time_lies_between_two_files(
    deep: Deep, groups: Groups, clock: RequestClock, busy: bool
) -> None:
    """``read_at`` is no later than the first request for its file, and no earlier than the last one
    for the file read before it: a time for the whole group, or one taken after the read, would
    date rights too new."""
    files = Files(groups.wires)
    ended: list[int] = []
    if busy:
        groups.before_confirm.append(lambda: stir(deep.area.root))
        groups.after_confirm.append(lambda: ended.append(groups.wires.total()))
    batch = await FileShareConnector().permissions_of(deep.src, _refs(deep.ids))
    assert groups.confirmed == [not busy]
    names = {ext: name for name, ext in deep.ids.items()}
    taken = sorted((clock.at(read_at), names[ext]) for ext, read_at in times(batch).items())
    assert [name for _, name in taken] == ["top", "d/one", "d/two", "d/e/x", "d/e/y"]
    at = [requests for requests, _ in taken]
    if busy:
        depth = {name: 3 + name.count("/") for name in deep.ids}
        starts = [ended[0]]
        for _, name in taken[:-1]:
            starts.append(starts[-1] + 13 * depth[name] + 9)
        assert at == starts
    else:
        assert at == [0, *files.closed[:4]]


async def test_a_file_narrowed_after_its_own_read(
    deep: Deep, groups: Groups, clock: RequestClock
) -> None:
    """A group confirms directories, not files: its answer is the older evidence, under the older
    time, and the next call has the new one."""
    first = deep.ids["top"]
    narrowed_at: list[int] = []

    def narrow() -> None:
        deep.area.grant("in/top", GROUP)
        narrowed_at.append(groups.wires.total())

    groups.when(LAST, DESCRIBE, narrow)
    batch = await FileShareConnector().permissions_of(deep.src, _refs(deep.ids))
    assert groups.confirmed == [True]
    found = {answer.external_id: outcome(answer) for answer in batch.answers}
    assert found[first] == deep.area.everyone
    assert clock.at(times(batch)[first]) == 0 < narrowed_at[0]
    assert (await together(deep.src, _refs(deep.ids)))[first] == _narrowed(deep.area)


# A busy share (criterion 6) -----------------------------------------------------------------


async def test_a_busy_share_is_read_exactly_twice(deep: Deep, groups: Groups) -> None:
    """Entries are made in every directory of the source during the group."""
    refs = _refs(deep.ids)
    expected = await alone(deep.src, refs)
    groups.confirmed.clear()  # each read by itself is a group of one (``docs/work/M12-105.md``)
    root = deep.area.root / "in"
    support.settle()

    def busy(name: str, args: tuple[Any, ...]) -> None:
        if groups.phase == IN_GROUP and name == "create" and args[1] == DESCRIBE:
            for directory in (root, root / "d", root / "d" / "e"):
                stir(directory)

    groups.wires.hooks.append(busy)
    ended: list[int] = []
    groups.after_confirm.append(lambda: ended.append(groups.wires.total()))
    assert await together(deep.src, refs) == expected
    assert groups.confirmed == [False]
    second = groups.wires.total() - ended[0]
    assert second == sum(13 * (3 + name.count("/")) + 9 for name in deep.ids)
