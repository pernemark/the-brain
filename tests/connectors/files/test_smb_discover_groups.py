"""The groups of ``discover`` over SMB, and ``read_file`` in a group (``docs/work/M12-71.md``
criteria 4 to 6 and 8): what an unconfirmed group leaves behind, a busy share, errors, and how far
a directory read for one file serves another. Races and errors at the wire (``group_seam``),
against the stand-in. Synthetic trees only.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Iterator

import pytest

from brain.connectors.files import FileShareConnector, smb_backend
from brain.connectors.files import groups as grouping
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import Vanished, open_backend
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.smb_facts import Facts
from brain.connectors.files.smb_paths import ATTRIBUTES, READ, Paths, record_root
from brain.connectors.files.smb_status_policy import ACCESS_DENIED, OBJECT_NAME_NOT_FOUND
from brain.core.connector_api import Discovery, ItemRef
from tests.connectors.files import smb_support, support
from tests.connectors.files.group_seam import CONFIRM, GROUP, NONE, Groups, stir, without_cache
from tests.connectors.files.scripted_wire import ScriptedWire
from tests.connectors.files.smb_support import Area, HostWriter, Wires
from tests.connectors.files.test_smb_groups import (
    CONTENT,
    FILES,
    IO_ERROR,
    _busy,
    _fail,
    _opens,
    _source,
)

pytestmark = pytest.mark.anyio
D = 3  # the directories from the share root to that of ``d/a``
READ_ALONE = 10 * D + 24
READ_FILE = 24  # its part for the file itself
LOOKED_AT = 6  # a directory's first read in a group, and its confirmation


@pytest.fixture
def area() -> Iterator[Area]:
    for made in smb_support.area_fixture():
        HostWriter(made.root).directory("d")
        for name in FILES:
            HostWriter(made.root).file(name, CONTENT)
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)
    support.settle()
    return Groups(monkeypatch, wires)


def _paths(result: Discovery) -> list[str | None]:
    return [item.ref.path for item in result.items]


async def _discover(area: Area, limit: int | None = None) -> Discovery:
    return await support.discover(_source(area, limit=limit), guard=False)


# Dropped whole (criterion 4) ----------------------------------------------------------------


async def test_a_file_gone_before_the_second_try_is_not_listed(area: Area, groups: Groups) -> None:
    groups.before_confirm.append(lambda: os.unlink(area.root / "d" / "a"))
    result = await _discover(area)
    assert groups.confirmed == [False]
    assert _paths(result) == [name for name in FILES if name != "d/a"]


async def test_only_the_group_that_changed_is_done_again(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grouping, "SIZE", 3)  # d, d/a, d/b | d/c, d/e, top
    groups.before_confirm.append(lambda: stir(area.root / "d"))
    result = await _discover(area)
    assert groups.confirmed == [False, True]
    assert _paths(result) == list(FILES)
    read = _opens(groups.wires, READ)
    assert [read[_name(area, name)] for name in FILES] == [2, 2, 1, 1, 1]


# A busy share (criterion 5) -----------------------------------------------------------------


def _name(area: Area, path: str) -> str:
    return f"{area.name}\\{path}".replace("/", "\\")


async def test_a_busy_share_is_listed_once_and_read_twice(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grouping, "SIZE", 4)  # d, d/a, d/b, d/c | d/e, top
    quiet = await _discover(area)
    assert groups.confirmed == [True, True]
    groups.confirmed.clear()
    before = len(groups.wires.log())
    checked: list[str] = []  # the opens of ``d`` for a file of a second try
    groups.wires.hooks.append(
        lambda name, args: (
            checked.append(name)
            if groups.phase == NONE and name == "create" and args[:2] == (inner, ATTRIBUTES)
            else None
        )
    )
    inner = _name(area, "d")
    _busy(area, groups)
    assert await _discover(area) == quiet
    assert groups.confirmed == [False, False]
    read = _opens(groups.wires, READ, before)
    assert [read[_name(area, name)] for name in FILES] == [2] * len(FILES)
    # Four files of ``d``, each with its own check and re-check, and the listing's own two.
    assert len(checked) == 2 * 4 + 2


@pytest.mark.parametrize("change", [0, 1])
def test_a_change_time_that_is_no_time_confirms_no_group(change: int) -> None:
    """Two of them are equal, so an exchange that was undone would not show."""

    class Timeless(ScriptedWire):
        def query_info(
            self, file_id: bytes, kind: int, klass: int, limit: int, extra: int = 0
        ) -> bytes:
            found = super().query_info(file_id, kind, klass, limit, extra)
            if (kind, klass) != (w.INFO_FILE, w.FILE_BASIC):
                return found
            return found[:24] + struct.pack("<Q", change) + found[32:]

    for wire, confirmed in ((ScriptedWire(), True), (Timeless(), False)):
        facts = Facts(Paths(wire, record_root(wire, ("in",))))
        assert facts.parent_id(("d",)) == wire.id_of("in\\d")  # the path is there all the same
        assert facts.confirm() is confirmed


# Errors (criterion 6) -----------------------------------------------------------------------


def _reading(area: Area, groups: Groups, race: str) -> None:
    """Something happens to ``d/b`` when it is opened for reading, in a group or not."""
    done: list[bool] = []
    path = area.root / "d" / "b"

    def hook(name: str, args: tuple[object, ...]) -> None:
        if name != "create" or not str(args[0]).endswith("\\d\\b") or args[1] != READ:
            return
        if race == "vanishes" and not done:
            path.unlink()
        elif race == "grows" and not done:
            path.write_bytes(CONTENT * 10)
        done.append(True)
        if race == "unreadable":
            raise w.WireStatus(ACCESS_DENIED)

    groups.wires.hooks.append(hook)


@pytest.mark.parametrize("race", ["vanishes", "unreadable", "grows"])
async def test_a_file_that_fails_in_a_group(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    """As without a group: gone, it is left out; unreadable or too large, it has its marker."""
    entry = os.lstat(area.root / "d" / "b")
    _reading(area, groups, race)
    result = await _discover(area, limit=20)
    found = {str(item.ref.path): item for item in result.items}
    assert list(found) == [name for name in FILES if race != "vanishes" or name != "d/b"]
    for name in {*FILES, *found} - {"d/b"}:
        assert str(found[name].ref.source_revision).startswith("sha256:")
    if race != "vanishes":
        marker = found["d/b"].ref.source_revision
        assert found["d/b"].status == "available"
        assert str(marker).startswith(f"meta:{len(CONTENT)}:{entry.st_mtime_ns // 100}")
    assert groups.confirmed == [race != "vanishes"]


async def test_a_file_rewritten_during_its_read_in_a_group(area: Area, groups: Groups) -> None:
    """No directory moves, so the group is confirmed: only the file's third open tells."""
    path = area.root / "d" / "b"
    os.utime(path, ns=(10**18, 10**18))  # an old mtime: the rewrite below changes it
    opened: list[bool] = []
    done: list[bool] = []

    def rewrite(name: str, args: tuple[object, ...]) -> None:
        if name == "create" and args[1] == READ:
            opened[:] = [str(args[0]).endswith("\\d\\b")]
        if name == "read" and opened == [True] and not done:
            done.append(True)
            with open(path, "r+b") as file:
                file.write(CONTENT[::-1])

    groups.wires.hooks.append(rewrite)
    result = await _discover(area)
    assert done == [True]
    assert groups.confirmed == [True]
    assert _paths(result) == [name for name in FILES if name != "d/b"]


async def test_a_file_exchanged_before_it_is_read_in_a_group(area: Area, groups: Groups) -> None:
    """Between its first open and the one it is read from: refused by its id, before a read."""
    number = smb_support.inode(area.root / "d" / "a")
    groups.when("\\d\\a", READ, lambda: os.rename(area.root / "d" / "b", area.root / "d" / "a"))
    async with open_backend(_source(area)) as backend:
        await backend.begin_group()
        with pytest.raises(Vanished):
            await backend.read_file(("d", "a"), number, 1000)
        with pytest.raises(Vanished):  # and by its first open
            await backend.read_file(("d", "a"), number, 1000)
        assert not [name for name, _ in groups.wires.log() if name == "read"]
        assert not await backend.end_group()


@pytest.mark.parametrize(
    ("status", "first"), [(OBJECT_NAME_NOT_FOUND, None), (ACCESS_DENIED, "meta:")]
)
async def test_a_directory_that_fails_for_one_file(
    area: Area, groups: Groups, status: int, first: str | None
) -> None:
    """It fails that file as it does without a group, and the next one reads it again."""
    _fail(groups, GROUP, "\\d", w.WireStatus(status), ATTRIBUTES)
    result = await _discover(area)
    assert groups.confirmed == [True]
    found = {str(item.ref.path): str(item.ref.source_revision) for item in result.items}
    assert list(found) == [name for name in FILES if first is not None or name != "d/a"]
    if first is not None:
        assert found["d/a"].startswith(first)
    for name in FILES[1:]:
        assert found[name].startswith("sha256:")


@pytest.mark.parametrize("phase", [GROUP, CONFIRM])
@pytest.mark.parametrize("error", [w.WireStatus(IO_ERROR), w.WireFailure()], ids=["status", "wire"])
async def test_a_failure_fails_the_listing(
    area: Area, groups: Groups, phase: str, error: Exception
) -> None:
    _fail(groups, phase, "\\d", error, ATTRIBUTES)
    with pytest.raises(ListingFailed) as raised:
        await _discover(area)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize("status", [OBJECT_NAME_NOT_FOUND, ACCESS_DENIED])
async def test_a_directory_gone_or_closed_at_the_confirmation(
    area: Area, groups: Groups, status: int
) -> None:
    quiet = await _discover(area)
    groups.confirmed.clear()
    _fail(groups, CONFIRM, "\\d", w.WireStatus(status), ATTRIBUTES)
    assert await _discover(area) == quiet
    assert groups.confirmed == [False]


# Not further than that (criterion 8) --------------------------------------------------------


async def test_a_read_outside_a_group_checks_its_whole_chain(area: Area, groups: Groups) -> None:
    number = smb_support.inode(area.root / "d" / "a")
    inner = _name(area, "d")
    async with open_backend(_source(area)) as backend:

        async def cost() -> int:
            before = groups.wires.total()
            await backend.read_file(("d", "a"), number, 1000)
            return groups.wires.total() - before

        assert await cost() == READ_ALONE
        for _ in range(2):  # a second group reads each directory again
            await backend.begin_group()
            assert [await cost(), await cost()] == [LOOKED_AT * D + READ_FILE, READ_FILE]
            before = groups.wires.total()
            assert await backend.end_group()
            assert groups.wires.total() - before == LOOKED_AT * D
        before = len(groups.wires.log())
        assert await cost() == READ_ALONE
        assert _opens(groups.wires, ATTRIBUTES, before)[inner] == 2


async def test_each_group_and_call_of_a_reconcile_reads_its_directories_again(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grouping, "SIZE", 4)  # d, d/a, d/b, d/c | d/e, top
    calls = []
    for _ in range(2):
        before = len(groups.wires.log())
        await _discover(area)
        calls.append(_opens(groups.wires, ATTRIBUTES, before)[_name(area, "d")])
    # Twice a group, and the listing of ``d`` checks it twice.
    assert calls == [2 * 2 + 2] * 2
    assert groups.confirmed == [True] * 4


async def test_fetch_and_permissions_take_nothing_from_a_group_of_a_pass(
    area: Area, wires: Wires, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``permissions`` is a confirmed group of one of its own (``docs/work/M12-105.md``)."""
    src = _source(area)
    ref = ItemRef(support.file_id(area.root / "d" / "a"), "d/a")
    connector = FileShareConnector()

    async def cost() -> list[int]:
        found = []
        for method in (connector.fetch, connector.permissions):
            before = wires.total()
            await method(src, ref)
            found.append(wires.total() - before)
        return found

    assert await cost() == [READ_ALONE, 16 * D + 9]
    without_cache(monkeypatch)
    assert await cost() == [READ_ALONE, 13 * D + 9]  # no group, so no confirmation
