"""A directory that moves while its access facts are read (``docs/work/M12-43.md`` criteria 1 to 4,
6 and 7): it is read again on the same handle until nothing moved, at most 8 times, and no read
during which something moved ever counts. The moves are forced at the wire (``busy_seam``), so
these tests show the rule and not the behaviour of a server; only
``test_a_change_on_the_server_during_a_read`` relies on what the stand-in itself reports.
Descriptors written over SMB, synthetic SIDs.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, smb_backend
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    NtItemAccess,
    Unreadable,
    Vanished,
    open_backend,
)
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.smb_paths import DESCRIBE
from brain.connectors.files.smb_status_policy import ACCESS_DENIED
from brain.core.connector_api import ItemRef, PermissionUnknown, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.busy_seam import IN_EVERY_READ, READS, Moving, in_reads
from tests.connectors.files.group_seam import CONFIRM, Evidence, Groups, kinds, stir
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area, principal
from tests.connectors.files.smb_support import Wires

pytestmark = pytest.mark.anyio
FILES = ("in/d/a", "in/d/b", "in/top")
IO_ERROR = 0xC000_009C


@dataclass
class Tree:
    """``<area>/in`` is the source's root, with ``d`` (two files) and ``top``. ``paths`` are its
    directories from the share root down, ``ids`` the files by their path below the root."""

    area: NtArea
    src: Source
    paths: list[str]
    ids: dict[str, str]

    @property
    def d(self) -> str:
        return self.paths[3]

    async def access(self, name: str = "d/a") -> NtItemAccess:
        async with open_backend(self.src) as backend:
            found = await backend.access(tuple(name.split("/")), self.number(name))
        assert type(found) is NtItemAccess
        return found

    def number(self, name: str) -> int:
        return int(self.ids[name].removeprefix("fid:"))

    async def permissions(self, name: str = "d/a") -> frozenset[str] | None:
        ref = ItemRef(self.ids[name], name)
        try:
            found = await FileShareConnector().permissions(self.src, ref)
        except PermissionUnknown:
            return None
        return frozenset(found.principal_strings())

    def narrow(self) -> None:
        self.area.grant("in/d", GROUP)

    def widen(self) -> None:
        self.area.grant("in/d", EVERYONE)

    @property
    def narrowed(self) -> frozenset[str]:
        return frozenset({principal(self.area.account), principal(GROUP)})


@pytest.fixture
def tree() -> Iterator[Tree]:
    with nt_area(smb_support.stand_in(), f"b-{uuid.uuid4().hex[:12]}") as area:
        area.directory("in")
        area.directory("in/d")
        for name in FILES:
            area.file(name)
        base = area.name
        yield Tree(
            area,
            smb_support.smb_source(area.stand, f"{base}/in"),
            ["", base, f"{base}\\in", f"{base}\\in\\d"],
            {name.removeprefix("in/"): area.external_id(name) for name in FILES},
        )


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)
    return Groups(monkeypatch, wires)


def _first_look(groups: Groups) -> Callable[[], bool]:
    """Moves for the read itself and not for the confirmation after it: ``permissions`` is a
    confirmed group of one (``docs/work/M12-105.md`` decision 5)."""
    return lambda: groups.phase != CONFIRM


# A move in some reads (criteria 1 and 2) ----------------------------------------------------


@pytest.mark.parametrize(
    ("depth", "what"),
    [(0, "change"), (1, "change"), (2, "change"), (3, "change"), (3, "attributes")],
    ids=["share root", "share_path", "root", "directory", "directory's attributes"],
)
async def test_a_move_in_the_first_read_changes_nothing(
    tree: Tree, groups: Groups, monkeypatch: pytest.MonkeyPatch, depth: int, what: str
) -> None:
    """At each depth: ``access``, ``root_access``, ``permissions``, the first pass, and the guard
    of a later one."""
    evidence = Evidence(monkeypatch)
    support.settle()

    async def results() -> list[Any]:
        async with open_backend(tree.src) as backend:
            root = await backend.root_access()
        src = smb_support.smb_source(tree.area.stand, f"{tree.area.name}/in")
        first, _, checkpoint = await support.full_pass(src, guard=False)
        second, _, _ = await support.full_pass(src, checkpoint, guard=False)
        found = [(c.kind, c.path, c.external_id, c.change_key) for c in first]
        return [await tree.access(), root, await tree.permissions(), found, second, evidence.take()]

    quiet = await results()
    assert len(quiet[3]) == len(FILES)
    assert quiet[4] == []
    groups.confirmed.clear()
    moving = Moving(
        groups.wires,
        tree.paths[depth],
        in_reads(1),
        what=what,
        when=lambda: groups.phase != CONFIRM,
    )
    assert await results() == quiet
    assert set(groups.confirmed) == {True}
    assert set(moving.asked) == {6}


@pytest.mark.parametrize("change", ["entry", "descriptor"])
async def test_a_change_on_the_server_during_a_read(tree: Tree, wires: Wires, change: str) -> None:
    """Nothing is simulated: an entry made and removed, or the directory narrowed, before the
    third request. The stand-in shows it on the open handle, and the read is repeated."""
    support.settle()
    made = tree.narrow if change == "descriptor" else lambda: stir(tree.area.root / "in" / "d")
    moving = Moving(wires, tree.d, [], {3: made}, handles=1)
    found = (await tree.access()).nodes[3]
    assert moving.asked == [6]
    assert found == (await tree.access()).nodes[3]


async def test_the_first_read_without_a_move_counts(
    tree: Tree, wires: Wires, groups: Groups
) -> None:
    """Seven reads move, each with another descriptor; the result is the one of the eighth."""
    moves = in_reads(READS - 1, 3)
    actions = {request: tree.narrow if request % 2 else tree.widen for request in moves}
    moving = Moving(wires, tree.d, moves, actions, handles=1)
    found = (await tree.access()).nodes[3]
    assert moving.asked == [3 * READS]
    assert found.descriptor == tree.area.writer.descriptor("in/d")
    moving = Moving(wires, tree.d, in_reads(READS - 1, 3), when=_first_look(groups))
    assert await tree.permissions() == tree.narrowed
    assert moving.asked == [3 * READS]


@pytest.mark.parametrize("what", ["change", "attributes"])
async def test_a_directory_that_moves_in_every_read(tree: Tree, groups: Groups, what: str) -> None:
    """24 requests and it is ``Vanished``: its files have no evidence, and none is deleted."""
    support.settle()
    first, _, checkpoint = await support.full_pass(tree.src, guard=False)
    assert len(first) == len(FILES)
    moving = Moving(groups.wires, tree.d, IN_EVERY_READ, what=what)
    with pytest.raises(Vanished):
        await tree.access()
    assert moving.asked == [3 * READS]
    assert await tree.permissions() is None
    assert await tree.permissions("top") is not None
    found, _, _ = await support.full_pass(tree.src, checkpoint, guard=False)
    assert "deleted" not in kinds(found).values()
    assert set(moving.asked) == {3 * READS}


@pytest.mark.parametrize("depth", range(3), ids=["share root", "share_path", "root"])
async def test_a_root_that_moves_in_every_read_fails_the_call(
    tree: Tree, wires: Wires, depth: int
) -> None:
    _, _, checkpoint = await support.full_pass(tree.src, guard=False)
    moving = Moving(wires, tree.paths[depth], IN_EVERY_READ)
    async with open_backend(tree.src) as backend:
        with pytest.raises(Vanished):
            await backend.root_access()
    with pytest.raises(ListingFailed):
        await support.changes(tree.src, checkpoint, guard=False)
    assert moving.asked == [3 * READS] * 2


# What moved (criteria 3 and 4) --------------------------------------------------------------


@pytest.mark.parametrize("what", ["change", "attributes"])
@pytest.mark.parametrize("request_", [3, 4], ids=["in the middle of a read", "between two reads"])
async def test_a_directory_narrowed_during_its_read(
    tree: Tree, wires: Wires, request_: int, what: str
) -> None:
    """The first read holds the wide descriptor; the result holds the new one."""
    moves = [request_] if request_ == 3 else [2, request_]
    wide = await tree.permissions()
    moving = Moving(wires, tree.d, moves, {request_: tree.narrow}, what=what, handles=1)
    found = (await tree.access()).nodes[3]
    assert moving.asked == [6]
    assert found.descriptor == tree.area.writer.descriptor("in/d")
    tree.widen()
    assert await tree.permissions() == wide
    Moving(wires, tree.d, moves, {request_: tree.narrow}, what=what, handles=1)
    assert await tree.permissions() == tree.narrowed


@pytest.mark.parametrize("what", ["change", "attributes"])
async def test_a_swap_undone_inside_a_read_never_counts(
    tree: Tree, wires: Wires, groups: Groups, what: str
) -> None:
    """A narrow directory is wide only while each of three reads takes its descriptor. They look
    the same, so equal facts prove nothing; the fourth stands still."""
    wide = await tree.permissions()
    tree.narrow()
    actions = dict.fromkeys(in_reads(3, 2), tree.widen) | dict.fromkeys(in_reads(3, 3), tree.narrow)
    moving = Moving(wires, tree.d, in_reads(3), actions, what=what, when=_first_look(groups))
    assert wide != tree.narrowed
    assert await tree.permissions() == tree.narrowed
    # With ``attributes`` this seam holds a handle's first ``ChangeTime``, which is not the one the
    # confirmation then reads, so there is a second try.
    assert moving.asked == ([12] if what == "change" else [12, 12])


async def test_a_narrow_moment_inside_a_read_never_counts(
    tree: Tree, wires: Wires, groups: Groups
) -> None:
    """Wide, narrow, wide: the descriptor of the read that moved is the narrow one."""
    wide = await tree.permissions()
    actions = {2: tree.narrow, 3: tree.widen}
    moving = Moving(wires, tree.d, [2, 3], actions, when=_first_look(groups))
    assert await tree.permissions() == wide
    assert moving.asked == [6]


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (w.WireStatus(IO_ERROR), BackendFailure),
        (w.WireStatus(ACCESS_DENIED), Unreadable),
        (w.WireFailure(), BackendFailure),
    ],
    ids=["status", "refused", "wire"],
)
@pytest.mark.parametrize("request_", range(1, 7))
async def test_a_request_that_fails_is_not_repeated(
    tree: Tree, wires: Wires, request_: int, error: Exception, raised: type[BackendError]
) -> None:
    """In the first read or in a repeated one (decision 6)."""

    def fail() -> None:
        raise error

    moving = Moving(wires, tree.d, in_reads(1), {request_: fail})
    with pytest.raises(BackendError) as found:
        await tree.access()
    assert type(found.value) is raised
    assert moving.asked == [request_]


# A file, and the confirmation (criteria 6 and 7) --------------------------------------------


@pytest.mark.parametrize("what", ["change", "attributes"])
async def test_a_file_that_moves_once_is_vanished(tree: Tree, groups: Groups, what: str) -> None:
    support.settle()
    _, _, checkpoint = await support.full_pass(tree.src, guard=False)
    moving = Moving(groups.wires, f"{tree.d}\\a", in_reads(1), what=what)
    with pytest.raises(Vanished):
        await tree.access()
    assert await tree.permissions() is None
    assert await tree.permissions("d/b") is not None
    found, _, _ = await support.full_pass(tree.src, checkpoint, guard=False)
    assert "deleted" not in kinds(found).values()
    assert len(moving.asked) > 2
    assert set(moving.asked) == {3}


@pytest.mark.parametrize("depth", range(4), ids=["share root", "share_path", "root", "directory"])
async def test_a_move_during_the_confirmation(tree: Tree, groups: Groups, depth: int) -> None:
    """The directory is read once there, and the group is done again without the cache."""

    def opens(since: int) -> int:
        made = [args for name, args in groups.wires.log()[since:] if name == "create"]
        return sum(args[:2] == (f"{tree.d}\\a", DESCRIBE) for args in made)

    support.settle()
    moving = Moving(
        groups.wires, tree.paths[depth], in_reads(1), when=lambda: groups.phase == CONFIRM
    )
    batch = await support.changes(tree.src, None, guard=False)
    assert kinds(batch.changes) == dict.fromkeys(tree.ids.values(), "added")
    assert groups.confirmed == [False]
    assert moving.asked == [3]
    assert opens(0) == 2
