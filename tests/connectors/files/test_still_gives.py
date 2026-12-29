"""``still_gives`` of the file share (``docs/work/M12-105.md`` criteria 3, 4 and 6): a yes only for
the file at the ref's path, with its id, whose content read now is the ref's revision. A local tree
and the SMB stand-in; races are forced through the seams. Synthetic trees only."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from brain.connectors.files import FileShareConnector, local_read, passes
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import Unreadable
from brain.connectors.files.errors import ListingFailed, RootUnavailable
from brain.connectors.files.smb_paths import READ
from brain.core.connector_api import ConnectorError, ItemRef
from tests.connectors.files import smb_support, support
from tests.connectors.files.group_seam import CONFIRM, GROUP, NONE, Groups, stir
from tests.connectors.files.smb_nt import NtArea, nt_area
from tests.connectors.files.smb_relay import Relay
from tests.connectors.files.smb_support import Area, Connects, HostWriter, Wires
from tests.connectors.files.still_support import Share, given, ids
from tests.connectors.files.test_smb_groups import IO_ERROR
from tests.connectors.files.test_smb_limits import HANG, _silent_from, _until

pytestmark = pytest.mark.anyio
BACKENDS = pytest.mark.parametrize("share", ["local", "smb"], indirect=True)


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


@pytest.fixture
def nt() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"s-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.fixture
def share(request: pytest.FixtureRequest) -> Share:
    if request.param == "local":
        root: Path = request.getfixturevalue("open_root")
        return Share(root, HostWriter(root), lambda limit=None: support.source(root, limit))
    area: Area = request.getfixturevalue("area")
    return Share(
        area.root,
        HostWriter(area.root),
        lambda limit=None: smb_support.smb_source(area.stand, area.name, limit=limit),
    )


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch, wires: Wires) -> Groups:
    return Groups(monkeypatch, wires)


def _content_opens(wires: Wires, end: str) -> int:
    return sum(
        1
        for name, args in wires.log()
        if name == "create"
        and args[1] == READ
        and str(args[0]).endswith(end)
        and not args[2] & w.FILE_DIRECTORY_FILE
    )


# Right answers (criterion 3) ----------------------------------------------------------------


@BACKENDS
async def test_unchanged_and_other_bytes_with_the_times_set_back(share: Share) -> None:
    share.file("d/a", b"the text of before")
    share.file("d/b", b"synthetic")
    a, b = share.ref("d/a"), share.ref("d/b")
    assert await given(share.source(), a, b) == ids(a, b)
    before = os.stat(share.root / "d" / "a")
    (share.root / "d" / "a").write_bytes(b"the text of after!")
    os.utime(share.root / "d" / "a", ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(share.root / "d" / "a")
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert await given(share.source(), a, b) == ids(b)
    assert await given(share.source(), share.ref("d/a")) == ids(a)


@BACKENDS
async def test_a_file_that_is_not_there_as_it_was_is_not_given(share: Share) -> None:
    """Each decides nothing for the good file beside them."""
    names = ("good", "renamed", "replaced", "deleted", "linked", "symlinked", "big", "d/x")
    for name in names:
        share.file(name, b"synthetic")
    share.file("big", b"x" * 101)
    refs = [share.ref(name) for name in names]
    root = share.root
    os.rename(root / "renamed", root / "renamed-to")
    os.rename(root / "replaced", root / "replaced-was")
    share.file("replaced", b"synthetic")  # the same bytes: only the id differs
    os.unlink(root / "deleted")
    os.link(root / "linked", root / "linked-twice")
    os.rename(root / "symlinked", root / "symlinked-was")
    os.symlink("symlinked-was", root / "symlinked")
    os.rename(root / "d", root / "e")
    os.symlink("e", root / "d")  # a directory of the path is a link
    good = refs[0]
    nowhere = [
        ItemRef(good.external_id, None, good.source_revision),
        ItemRef("another id form", "good", good.source_revision),
        ItemRef("fid:2", "never", good.source_revision),
    ]
    assert await given(share.source(100), *refs) == ids(good)
    assert await given(share.source(100), good, *nowhere[1:]) == ids(good)
    assert await given(share.source(100), *nowhere[:1]) == set()


async def test_a_file_closed_to_the_platform_over_smb(nt: NtArea) -> None:
    for name in ("open", "closed"):
        nt.file(name)
    share = Share(nt.root, nt.writer, lambda: nt.source())  # type: ignore[arg-type]
    refs = share.ref("open"), share.ref("closed")
    nt.writer.set_dacl("closed", [])
    assert await given(nt.source(), *refs) == ids(refs[0])


async def test_a_file_the_local_account_may_not_read(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forced at the reading open: the tests may run as root, which no mode stops."""
    share = Share(open_root, HostWriter(open_root), lambda: support.source(open_root))
    share.file("open")
    share.file("closed", b"closed synthetic")
    refs = share.ref("open"), share.ref("closed")
    real = local_read.reopen
    closed = os.stat(open_root / "closed").st_ino

    def reopen(scope: Any, path_fd: int) -> int:
        if os.fstat(path_fd).st_ino == closed:
            raise Unreadable
        return real(scope, path_fd)

    monkeypatch.setattr(local_read, "reopen", reopen)
    assert await given(share.source(), *refs) == ids(refs[0])


@BACKENDS
async def test_fifty_files_in_fifty_directories(share: Share) -> None:
    names = [f"d{number}/f" for number in range(50)]
    for name in names:
        share.file(name, name.encode())
    refs = [share.ref(name) for name in names]
    assert await given(share.source(), *refs[::-1]) == ids(*refs)


@pytest.mark.parametrize("busy", [False, True], ids=["quiet", "busy"])
async def test_files_of_more_than_a_group_holds(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch, busy: bool
) -> None:
    """Three groups on one connection; on a busy share each is done exactly twice."""
    share = Share(
        area.root, HostWriter(area.root), lambda: smb_support.smb_source(area.stand, area.name)
    )
    names = ("d/a", "d/b", "d/c", "d/e", "d/f")
    for name in names:
        share.file(name, b"0123456789")
    refs = [share.ref(name) for name in names]
    monkeypatch.setattr(passes, "HASH_BUDGET", 20)
    support.settle()
    connects = Connects(monkeypatch)
    if busy:

        def stirred(name: str, args: tuple[Any, ...]) -> None:
            if groups.phase == GROUP and name == "create" and args[1] == READ:
                stir(area.root / "d")

        groups.wires.hooks.append(stirred)
    assert await given(share.source(), *refs) == ids(*refs)
    assert groups.confirmed == [not busy] * 3
    assert len(connects.calls) == 1
    for name in names:
        assert _content_opens(groups.wires, name.replace("/", "\\")) == (2 if busy else 1), name


# Races (criterion 4) ------------------------------------------------------------------------


@pytest.fixture
def inside(nt: NtArea) -> Share:
    """``<area>/in`` is the source's root and ``<area>/outside`` is not in it."""
    for name in ("in", "in/wide", "in/spare", "outside"):
        nt.directory(name)
    share = Share(
        nt.root / "in",
        HostWriter(nt.root / "in"),
        lambda: smb_support.smb_source(nt.stand, f"{nt.name}/in"),
    )
    for name in ("wide/a", "wide/b"):
        share.file(name)
    support.settle()
    return share


@pytest.mark.parametrize("phase", [GROUP, CONFIRM], ids=["in the group", "at the confirmation"])
async def test_a_directory_replaced_by_another_with_the_same_files(
    nt: NtArea, inside: Share, groups: Groups, phase: str
) -> None:
    """The group is not confirmed; the second try finds the files at their paths again."""
    refs = inside.ref("wide/a"), inside.ref("wide/b")

    def replace() -> None:
        os.rename(inside.root / "wide", inside.root / "aside")
        os.rename(inside.root / "spare", inside.root / "wide")
        for name in ("a", "b"):
            os.rename(inside.root / "aside" / name, inside.root / "wide" / name)

    if phase == GROUP:
        groups.when("\\wide\\b", READ, replace)
    else:
        groups.before_confirm.append(replace)
    assert await given(inside.source(), *refs) == ids(*refs)
    assert groups.confirmed == [False]


@pytest.mark.parametrize("undone", [False, True], ids=["left", "put back"])
@pytest.mark.parametrize("link", ["symbolic link", "junction"])
@pytest.mark.parametrize("phase", [GROUP, CONFIRM], ids=["in the group", "at the confirmation"])
async def test_a_directory_replaced_by_a_way_outside_the_root(
    nt: NtArea, inside: Share, groups: Groups, link: str, undone: bool, phase: str
) -> None:
    """The same files, moved outside the root: no yes rests on them there."""
    refs = inside.ref("wide/a"), inside.ref("wide/b")
    wide, away = f"{nt.name}\\in\\wide", nt.root / "outside" / "wide"

    def follow(name: str, args: tuple[Any, ...]) -> tuple[Any, ...]:
        path = str(args[0]) if name == "create" else ""
        if away.exists() and (path == wide or path.startswith(wide + "\\")):
            return (f"{nt.name}\\outside\\wide{path[len(wide) :]}", *args[1:])
        return args

    def out() -> None:
        os.rename(inside.root / "wide", away)
        if link == "symbolic link":
            os.symlink("../outside/wide", inside.root / "wide")
        else:
            groups.wires.rewrites.append(follow)

    def back() -> None:
        if link == "symbolic link":
            os.unlink(inside.root / "wide")
        os.rename(away, inside.root / "wide")

    if phase == GROUP:
        groups.when("\\wide\\b", READ, out)
    else:
        groups.before_confirm.append(out)
    if undone:
        groups.before_confirm.append(back)
    found = await given(inside.source(), *refs)
    assert groups.confirmed == [False]
    assert found == (ids(*refs) if undone else set())


@pytest.mark.parametrize("phase", [GROUP, CONFIRM], ids=["in the group", "at the confirmation"])
async def test_a_file_written_during_the_call(inside: Share, groups: Groups, phase: str) -> None:
    """The yes is of the read: what is written before it is a no, what is written after it was true
    when it was read, and the next call says no."""
    a, b = inside.ref("wide/a"), inside.ref("wide/b")

    def write() -> None:
        for name in ("a", "b"):
            (inside.root / "wide" / name).write_bytes(b"synthetic, edited")

    if phase == GROUP:
        groups.when("\\wide\\b", READ, write)
    else:
        groups.before_confirm.append(write)
    assert await given(inside.source(), a, b) == (ids(a) if phase == GROUP else ids(a, b))
    assert await given(inside.source(), a, b) == set()


async def test_a_local_directory_swapped_for_a_link_during_the_read(
    open_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(open_root, HostWriter(open_root), lambda: support.source(open_root))
    share.file("wide/a")
    ref = share.ref("wide/a")
    real = local_read.read_bounded

    def read_bounded(fd: int, max_bytes: int) -> bytes:
        content = real(fd, max_bytes)
        away = open_root.parent / "outside"
        os.rename(open_root / "wide", away)
        os.symlink(away, open_root / "wide")
        return content

    monkeypatch.setattr(local_read, "read_bounded", read_bounded)
    assert await given(share.source(), ref) == set()


# Errors (criterion 6) -----------------------------------------------------------------------


def _share(area: Area, **extra: Any) -> Share:
    share = Share(
        area.root,
        HostWriter(area.root),
        lambda: smb_support.smb_source(area.stand, area.name, **extra),
    )
    for name in ("a", "d/b", "d/c"):
        share.file(name)
    support.settle()
    return share


@pytest.mark.parametrize("place", ["first file", "last file", "confirmation", "second try", "root"])
async def test_a_lost_connection_gives_nobody_a_yes(
    area: Area, groups: Groups, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    share = _share(area)
    refs = [share.ref(name) for name in ("a", "d/b", "d/c")]
    connects = Connects(monkeypatch)

    def lost() -> None:
        groups.wires.opened[-1].inner.abort()

    if place == "first file":
        groups.when("\\a", READ, lost)
    elif place == "last file":
        groups.when("\\d\\c", READ, lost)
    elif place == "confirmation":
        groups.before_confirm.append(lost)
    elif place == "second try":
        groups.before_confirm.append(lambda: stir(area.root))
        groups.when("\\d\\c", READ, lost, phase=NONE)
    else:

        def refuse(name: str, args: tuple[Any, ...]) -> None:
            if name == "create" and str(args[0]).endswith("\\d\\c"):
                raise w.WireStatus(IO_ERROR)

        groups.wires.hooks.append(refuse)
        groups.after_confirm.append(lost)
    with pytest.raises(ConnectorError) as raised:
        await given(share.source(), *refs)
    # A connection lost in the group is found at its confirmation, which fails the call.
    fails_there = place in ("first file", "last file", "confirmation")
    assert type(raised.value) is (ListingFailed if fails_there else RootUnavailable)
    assert connects.held() == []


@pytest.mark.parametrize("place", ["group", "confirmation", "second try"])
async def test_a_cancelled_call_closes_its_socket(
    area: Area, monkeypatch: pytest.MonkeyPatch, wires: Wires, place: str
) -> None:
    with Relay(area.stand.host, area.stand.port) as relay:
        connects = Connects(monkeypatch)
        relay.connect = connects.original
        share = _share(area, port=relay.port)
        refs = [share.ref(name) for name in ("a", "d/b", "d/c")]
        groups = Groups(monkeypatch, wires)
        silent: list[int] = []

        def stop() -> None:
            _silent_from(relay, 0)
            silent.append(len(relay.client))

        if place == "group":
            groups.when("\\d\\b", READ, stop)
        elif place == "confirmation":
            groups.before_confirm.append(stop)
        else:
            groups.before_confirm.append(lambda: stir(area.root))
            groups.when("\\d\\b", READ, stop, phase=NONE)
        src = share.source()
        with anyio.fail_after(HANG):
            task = asyncio.create_task(FileShareConnector().still_gives(src, tuple(refs)))
            await _until(lambda: bool(silent) and len(relay.client) > silent[0])
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert connects.held() == []
