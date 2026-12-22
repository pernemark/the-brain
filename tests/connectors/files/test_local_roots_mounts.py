"""No mount point below the covering allowed root (``docs/work/M04-10.md`` criterion 2, decision 3).

``roots_policy.covering`` is the shortest prefix of the configured root that the operator's list
allows; every directory from it down to the configured root must have its ``st_dev`` and mount id
(``local_volume``), else the root is "root unavailable": ``discover`` and ``changes`` raise it,
``fetch`` fails, ``permissions`` raises ``PermissionUnknown``, and nothing below the mount is
listed or read.

As root, real ``tmpfs`` and bind mounts; unprivileged, seams over ``local_volume.device`` and
``local_volume.mount`` that report the facts a mount would. Synthetic trees only; the principal
host is under ``.test``.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from brain.connectors.files import (
    FileShareConnector,
    local_fs,
    local_volume,
    mount_calc,
    roots_policy,
)
from brain.connectors.files.backend import BackendFailure
from brain.core.connector_api import (
    ConnectorError,
    ItemRef,
    LocalRoots,
    PermissionUnknown,
    Source,
)
from brain.testing.local_roots import local_roots_for
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, is_root, open_fds, write

pytestmark = pytest.mark.anyio
HOST = "mounts.test"
CANARY = b"LEAK-CANARY-MOUNT-CONTENT"
CANARY_NAME = "LEAK-CANARY-MOUNT-NAME.txt"
UNAVAILABLE = "the file share root is unavailable"
FAKE_DEVICE = 987_654_321
FAKE_MOUNT = 999_991


# --- the covering root (pure) ------------------------------------------------------------


def _allows(roots: list[str], asked: list[str]) -> Callable[[str], bool]:
    view = local_roots_for(*roots)

    def allows(path: str) -> bool:
        asked.append(path)
        return view.allows(path)

    return allows


@pytest.mark.parametrize(
    ("roots", "root", "expected"),
    [
        (["/srv/a"], "/srv/a", "/srv/a"),  # equal to an allowed root
        (["/srv/a"], "/srv/a/b", "/srv/a"),  # under it
        (["/srv/a"], "/srv/a/b/c", "/srv/a"),  # two levels under it
        (["/srv/a", "/srv/a/b"], "/srv/a/b/c", "/srv/a"),  # nested: the outer one
        (["/srv/a/b", "/srv/a"], "/srv/a/b", "/srv/a"),  # in either order
        (["/srv/a"], "/srv/ab/c", None),  # a shared prefix is no prefix
        (["/srv/a"], "/srv", None),  # the parent
        ([], "/srv/a", None),  # no allowed prefix
        (["/data/x"], "/srv/a", None),
    ],
)
def test_the_covering_root(roots: list[str], root: str, expected: str | None) -> None:
    asked: list[str] = []
    assert roots_policy.covering(root, _allows(roots, asked)) == expected
    # only prefixes of the root, shortest first, and nothing after the first allowed one
    assert asked == roots_policy.prefixes(root)[: len(asked)]
    assert expected is None or asked[-1] == expected


def test_prefixes_and_depth() -> None:
    assert roots_policy.prefixes("/srv/a/b") == ["/srv", "/srv/a", "/srv/a/b"]
    assert roots_policy.prefixes("/") == []
    assert roots_policy.prefixes("relative/a") == []
    assert roots_policy.depth("/srv/a/b") == 3


def test_the_policy_does_no_io() -> None:
    source = Path(roots_policy.__file__).read_text(encoding="utf-8")
    for banned in ("import os", "open(", "pathlib", "subprocess"):
        assert banned not in source


@pytest.mark.parametrize(
    ("chain", "expected"),
    [
        ([], False),  # nothing to compare
        ([(1, None), (1, None), (1, None)], False),  # every mount id unknown
        ([(1, None)], False),  # the covering root alone, its mount id unknown
        ([(1, None), (1, 5)], False),  # the first unknown
        ([(1, 5), (1, None)], False),  # a later one unknown
        ([(1, 5), (2, 5), (1, 5)], False),  # another st_dev
        ([(1, 5), (1, 6), (1, 5)], False),  # another mount id (a bind mount)
        ([(1, 5), (1, 5), (1, 5)], True),  # one volume, one mount
        ([(1, 5)], True),  # the configured root is the covering root
    ],
)
def test_one_mount(chain: list[tuple[int, int | None]], expected: bool) -> None:
    assert mount_calc.one_mount(chain) is expected


def test_a_depth_outside_the_chain_checks_nothing(tmp_path: Path) -> None:
    """``chain_from`` gives no descriptor for a depth that does not fit, so ``one_mount`` of the
    empty chain refuses; never the root's descriptor alone."""
    _, _, share = _tree(tmp_path)
    root = local_fs.open_root(str(share))
    try:
        size = len(root.ancestors) + 1
        for depth in (0, -1, size, size + 1, True):
            assert local_volume.chain_from(root, depth) == ()
            assert not local_volume.same_mount(root, depth)
        assert local_volume.chain_from(root, size - 1) == (root.fd,)
    finally:
        local_fs.close_root(root)


# --- helpers -----------------------------------------------------------------------------


def _src(root: Path, roots: LocalRoots) -> Source:
    return support.source_with(root, {"principal_host": HOST}, roots=roots)


def _no_canary(value: object) -> None:
    text = repr(value)
    assert CANARY.decode() not in text
    assert CANARY_NAME not in text


async def _unavailable(src: Source, ref: ItemRef) -> None:
    """Every method fails and nothing below the root appears in any outcome."""
    connector = FileShareConnector()
    for call in (lambda: connector.discover(src), lambda: connector.changes(src, None)):
        with pytest.raises(ConnectorError) as raised:
            await call()
        assert str(raised.value) == UNAVAILABLE
        assert raised.value.__context__ is None
        _no_canary((raised.value, raised.value.args))
    with pytest.raises(ConnectorError) as fetched:
        await connector.fetch(src, ref)
    _no_canary((fetched.value, fetched.value.args))
    with pytest.raises(PermissionUnknown) as unknown:
        await connector.permissions(src, ref)
    _no_canary((unknown.value, unknown.value.args))


async def _works(src: Source, root: Path) -> None:
    ref = ItemRef(file_id(root / CANARY_NAME), CANARY_NAME)
    found = await support.discover(src)
    assert support.ids(found) == {CANARY_NAME: (ref.external_id, "available", None)}
    assert (await support.fetch(src, ref)).content == CANARY


def _tree(base: Path) -> tuple[Path, Path, Path]:
    """``allowed/mid/share`` holding the canary file: (allowed, mid, share)."""
    allowed = base.resolve() / "allowed"
    mid = allowed / "mid"
    share = mid / "share"
    write(share, CANARY_NAME, CANARY)
    return allowed, mid, share


def _ref(share: Path) -> ItemRef:
    return ItemRef(file_id(share / CANARY_NAME), CANARY_NAME)


# --- seams (unprivileged) ----------------------------------------------------------------


class Seam:
    """``local_volume.device`` and ``.mount`` reporting a fake device or mount id for the
    directories whose inode is in ``devices`` or ``mounts`` (or ``None`` for those in
    ``unknown``), the real values for every other descriptor."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.devices: set[int] = set()
        self.mounts: set[int] = set()
        self.unknown: set[int] = set()
        self.all_unknown = False
        self.failing: set[int] = set()  # inodes whose ``device`` read fails
        self.seen: list[int] = []
        real_device, real_mount = local_volume.device, local_volume.mount

        def device(fd: int) -> int:
            inode = os.fstat(fd).st_ino
            self.seen.append(inode)
            if inode in self.failing:
                raise BackendFailure
            return FAKE_DEVICE if inode in self.devices else real_device(fd)

        def mount(fd: int) -> int | None:
            inode = os.fstat(fd).st_ino
            if self.all_unknown or inode in self.unknown:
                return None
            return FAKE_MOUNT if inode in self.mounts else real_mount(fd)

        monkeypatch.setattr(local_volume, "device", device)
        monkeypatch.setattr(local_volume, "mount", mount)


@pytest.fixture
def seam(monkeypatch: pytest.MonkeyPatch) -> Seam:
    return Seam(monkeypatch)


def _inode(path: Path) -> int:
    return os.stat(path).st_ino


async def test_the_chain_is_checked_from_the_covering_root(tmp_path: Path, seam: Seam) -> None:
    allowed, mid, share = _tree(tmp_path)
    await _works(_src(share, local_roots_for(allowed)), share)
    chain = [_inode(allowed), _inode(mid), _inode(share)]  # once per contract call, in order
    assert seam.seen
    assert seam.seen == chain * (len(seam.seen) // len(chain))


async def test_another_device_in_the_middle_is_refused(tmp_path: Path, seam: Seam) -> None:
    allowed, mid, share = _tree(tmp_path)
    seam.devices.add(_inode(mid))
    await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))


async def test_another_device_at_the_root_is_refused(tmp_path: Path, seam: Seam) -> None:
    allowed, _, share = _tree(tmp_path)
    seam.devices.add(_inode(share))
    await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))


async def test_the_same_device_on_another_mount_is_refused(tmp_path: Path, seam: Seam) -> None:
    """A bind mount of the same filesystem: ``st_dev`` equal, mount id not."""
    allowed, mid, share = _tree(tmp_path)
    seam.mounts.add(_inode(mid))
    await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))


async def test_an_unknown_mount_id_is_refused(tmp_path: Path, seam: Seam) -> None:
    allowed, _, share = _tree(tmp_path)
    seam.unknown.add(_inode(allowed))
    await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))


async def test_every_mount_id_unknown_is_refused(tmp_path: Path, seam: Seam) -> None:
    """``/proc/self/fdinfo`` unreadable for every descriptor: the check never falls back to
    ``st_dev`` alone (which a bind mount of the same filesystem would pass)."""
    allowed, _, share = _tree(tmp_path)
    seam.all_unknown = True
    await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))


@pytest.mark.parametrize("where", ["covering", "middle", "root"])
async def test_a_failed_device_read_is_refused(tmp_path: Path, seam: Seam, where: str) -> None:
    allowed, mid, share = _tree(tmp_path)
    seam.failing.add(_inode({"covering": allowed, "middle": mid, "root": share}[where]))
    await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))


async def test_a_refused_root_leaves_no_descriptor_open(
    tmp_path: Path, seam: Seam, recorder: OsRecorder
) -> None:
    """Every descriptor of the chain is closed when the mount check refuses the root, on every
    method (the recorder sees each open and close; the process's own count agrees)."""
    allowed, mid, share = _tree(tmp_path)
    seam.mounts.add(_inode(mid))
    before = open_fds()
    for _ in range(3):
        await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))
    assert recorder.violations == []
    assert recorder.opened == set()
    assert open_fds() == before


async def test_an_allowed_root_on_its_own_mount_works(tmp_path: Path, seam: Seam) -> None:
    """The whole allowed tree on another device and mount than the directories above it: the
    check starts at the covering root, so this works (a check from ``/`` would refuse it)."""
    allowed, mid, share = _tree(tmp_path)
    tree = {_inode(allowed), _inode(mid), _inode(share)}
    seam.devices |= tree
    seam.mounts |= tree
    await _works(_src(share, local_roots_for(allowed)), share)


async def test_nested_allowed_roots_across_a_mount_are_refused(tmp_path: Path, seam: Seam) -> None:
    """Decision 3's documented consequence: with both ``allowed`` and ``allowed/mid`` listed and
    ``mid`` on its own mount, the covering root is ``allowed`` and the root is refused; listing
    only the inner root works."""
    allowed, mid, share = _tree(tmp_path)
    inner = {_inode(mid), _inode(share)}
    seam.devices |= inner
    seam.mounts |= inner
    await _unavailable(_src(share, local_roots_for(allowed, mid)), _ref(share))
    await _works(_src(share, local_roots_for(mid)), share)


# --- real mounts (root only) -------------------------------------------------------------


def _run(*args: str) -> bool:
    try:
        done = subprocess.run(args, capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


@contextmanager
def _mounted(*args: str) -> Iterator[None]:
    """``mount <args>``, the last argument the mount point; unmounted afterwards. Skips with the
    reason when this process may not mount."""
    if not is_root():
        pytest.skip("mounting needs root (CAP_SYS_ADMIN); the seam cases cover this unprivileged")
    if not _run("mount", *args):
        pytest.skip("mount failed here (no CAP_SYS_ADMIN or no tmpfs); the seam cases cover this")
    try:
        yield
    finally:
        if not _run("umount", args[-1]):
            _run("umount", "-l", args[-1])


async def test_a_tmpfs_between_the_allowed_and_the_configured_root(tmp_path: Path) -> None:
    allowed = tmp_path.resolve() / "allowed"
    mid = allowed / "mid"
    mid.mkdir(parents=True)
    with _mounted("-t", "tmpfs", "-o", "size=1m,mode=0755", "brain-test", str(mid)):
        share = mid / "share"
        write(share, CANARY_NAME, CANARY)
        await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))
        # the configured root on its own mount, listed itself (or its mount point), works
        await _works(_src(share, local_roots_for(share)), share)
        await _works(_src(share, local_roots_for(mid)), share)


async def test_a_root_that_is_a_mount_point_listed_itself_works(tmp_path: Path) -> None:
    own = tmp_path.resolve() / "own"
    own.mkdir()
    with _mounted("-t", "tmpfs", "-o", "size=1m,mode=0755", "brain-test", str(own)):
        write(own, CANARY_NAME, CANARY)
        await _works(_src(own, local_roots_for(own)), own)
        # listed from above, the mount point itself lies below the covering root
        await _unavailable(_src(own, local_roots_for(tmp_path.resolve())), _ref(own))


async def test_a_bind_mount_of_the_same_filesystem(tmp_path: Path) -> None:
    allowed = tmp_path.resolve() / "allowed"
    elsewhere = tmp_path.resolve() / "elsewhere"
    write(elsewhere / "share", CANARY_NAME, CANARY)
    mid = allowed / "mid"
    mid.mkdir(parents=True)
    with _mounted("--bind", str(elsewhere), str(mid)):
        share = mid / "share"
        assert os.stat(share).st_dev == os.stat(allowed).st_dev  # only the mount id differs
        await _unavailable(_src(share, local_roots_for(allowed)), _ref(share))
