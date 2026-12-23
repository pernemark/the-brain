"""The empty or unmounted root guard (``docs/work/M04-8.md`` criterion 6, decision 6).

With live known items, a root that lists nothing or whose mount M04-7 does not trust makes
``changes`` and ``discover`` raise the listing failure: nothing is reported, nothing deleted.
With nothing known an empty root is a valid empty source. Synthetic trees only.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.connectors.files import local_proc
from brain.connectors.files.backend import Entry
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import KnownItem, KnownItemsUnavailable, Source
from tests.connectors.files import support
from tests.connectors.files.support import Clock, Passes, write

pytestmark = pytest.mark.anyio
SYNTHETIC_MOUNT = 999_997


async def _refused(src: Source) -> None:
    for call in (
        lambda: support.changes(src, None, guard=False, apply=False),
        lambda: support.discover(src, guard=False),
    ):
        with pytest.raises(ListingFailed) as raised:
            await call()
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None


async def _known_source(root: Path, clock: Clock) -> Passes:
    write(root, "a.txt")
    write(root, "d/b.txt")
    passes = Passes(support.source(root), clock)
    assert len(await passes.run()) == 2
    return passes


def _empty(root: Path) -> None:
    os.unlink(root / "a.txt")
    os.unlink(root / "d" / "b.txt")
    os.rmdir(root / "d")


async def test_an_empty_root_with_live_items(root: Path, clock: Clock) -> None:
    passes = await _known_source(root, clock)
    _empty(root)
    await _refused(passes.src)
    with pytest.raises(ListingFailed):
        await passes.run(guard=False)
    assert not any(i.deleted for i in support.view_of(passes.src).items().values())


def _retype_root_mount(monkeypatch: pytest.MonkeyPatch, root: Path, fstype: str) -> None:
    """Every descriptor on the root's mount reports a synthetic mount of type ``fstype``, so the
    share is one mount still (``docs/work/M04-21.md``)."""
    real_mount_id, real_mountinfo = local_proc.mount_id, local_proc.mountinfo
    root_mount = support.mount_id_of(root)

    def mount_id(fd: int) -> int | None:
        found = real_mount_id(fd)
        return SYNTHETIC_MOUNT if found == root_mount else found

    def mountinfo() -> str | None:
        text = real_mountinfo()
        line = f"{SYNTHETIC_MOUNT} 1 0:98 / /synthetic rw,relatime - {fstype} synthetic rw\n"
        return None if text is None else text + line

    monkeypatch.setattr(local_proc, "mount_id", mount_id)
    monkeypatch.setattr(local_proc, "mountinfo", mountinfo)


@pytest.mark.parametrize("fstype", ["cifs", "nfs4", "fuse.sshfs"])
async def test_a_root_on_an_untrusted_filesystem(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, fstype: str
) -> None:
    passes = await _known_source(root, clock)
    _retype_root_mount(monkeypatch, root, fstype)
    await _refused(passes.src)


async def test_a_trusted_retyped_root_passes(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same seam with ``ext4`` passes, so the cases above fail for the type, not the seam."""
    passes = await _known_source(root, clock)
    _retype_root_mount(monkeypatch, root, "ext4")
    assert await passes.run() == []


async def test_a_root_replaced_by_an_empty_directory_on_another_mount(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A seam: the root lists nothing and its descriptor is on another (trusted) mount, as an
    empty directory mounted over the share would be."""
    passes = await _known_source(root, clock)
    _retype_root_mount(monkeypatch, root, "tmpfs")
    original = LocalBackend.list_directory

    async def listed(self: LocalBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return () if path == () else await original(self, path)

    monkeypatch.setattr(LocalBackend, "list_directory", listed)
    await _refused(passes.src)


async def test_an_empty_root_with_nothing_known(root: Path, clock: Clock) -> None:
    src = support.source(root)
    found, _, _ = await support.full_pass(src)
    assert found == []
    assert (await support.discover(src)).items == ()
    src = support.source(root)
    support.view_of(src).put(KnownItem("fid:1", "a.txt", True, None, "fs2d:" + "0" * 64))
    assert (await support.full_pass(src))[0] == []  # only a deleted item: nothing live


async def test_a_view_that_cannot_answer_fails_closed(root: Path) -> None:
    write(root, "a.txt")
    src = support.bare(support.source(root))
    for call in (
        lambda: support.changes(src, None, guard=False, apply=False),
        lambda: support.discover(src, guard=False),
    ):
        with pytest.raises(KnownItemsUnavailable):
            await call()


class _NoLookup(support.View):
    """A view whose ``live_after`` answers and whose ``lookup`` cannot."""

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        raise KnownItemsUnavailable


async def test_a_lookup_that_cannot_answer_fails_the_page(root: Path) -> None:
    """The walk never takes a failed lookup for "nothing known" (every file ``added``)."""
    write(root, "a.txt")
    src = support.source(root)
    await support.full_pass(src)
    view = _NoLookup()
    for item in support.view_of(src).items().values():
        view.put(item)
    with pytest.raises(KnownItemsUnavailable):
        await support.changes(support.with_view(src, view), None, guard=False, apply=False)


def _emptying(root: Path) -> Callable[[], None]:
    def run() -> None:
        for name in os.listdir(root):
            path = root / name
            if path.is_dir():
                for inner in os.listdir(path):
                    os.unlink(path / inner)
                os.rmdir(path)
            else:
                os.unlink(path)

    return run


async def test_a_root_emptied_during_the_sweep(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard passed at the call's start; the sweep finds deletions and checks again."""
    passes = await _known_source(root, clock)
    original = LocalBackend.stat_path
    empty = _emptying(root)

    async def stat_path(self: LocalBackend, path: tuple[str, ...]) -> Entry:
        if os.listdir(root):
            empty()
        return await original(self, path)

    monkeypatch.setattr(LocalBackend, "stat_path", stat_path)
    with pytest.raises(ListingFailed):
        await passes.run(guard=False)
