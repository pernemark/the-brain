"""A recurring state gets a new key, over the real engine on PostgreSQL (``docs/work/M04-8.md``
criterion 4 (a) to (d), decision 4).

Each case runs ``brain.core.ingest`` syncs over a real tree (``engine_rig``). Without the
``<link>`` part a recurring state would repeat an earlier key and the engine would skip it as a
replay: (a), (b) and (d) check that every event was applied and nothing counted ``replayed``.
Synthetic trees only.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from brain.connectors.files import local_proc
from brain.connectors.files.backend import Entry, FileRead, ItemAccess
from brain.connectors.files.local_backend import LocalBackend
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import HOST, files_rig, kinds, replayed
from tests.connectors.files.support import file_id, umask_zero, write
from tests.connectors.files.test_permission_changes import can_search_a_closed_directory

pytestmark = pytest.mark.anyio
SYNTHETIC_MOUNT = 999_996


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


def _tree(root: Path) -> Path:
    with umask_zero():
        path = write(root, "d/f.txt", b"synthetic")
        path.chmod(0o644)
        (root / "d").chmod(0o755)
    return path


@pytest.mark.parametrize("closed", [0o000, 0o700], ids=["mode-000", "owner-only"])
async def test_a_directory_closed_opened_closed(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, closed: int
) -> None:
    """(a): after the third sync the file's evidence is the closed one again."""
    root = open_root
    path = _tree(root)
    ext = file_id(path)
    lists_closed = closed != 0 or can_search_a_closed_directory()
    async with files_rig(engine_url, root, monkeypatch) as rig:
        await rig.sync()
        open_evidence = await rig.current_evidence(ext)
        seen = []
        try:
            for mode in (closed, 0o755, closed):
                (root / "d").chmod(mode)
                await rig.sync()
                seen.append(await rig.asset(ext))
                if lists_closed:
                    seen.append(await rig.current_evidence(ext))
        finally:
            (root / "d").chmod(0o755)
        assert await replayed(rig) == 0
        logged = await kinds(rig, ext)
        assert len(logged) == 4  # added, then three applied events
        if lists_closed:
            closed_evidence = seen[1]
            assert closed_evidence != open_evidence
            assert seen[3] == open_evidence
            assert seen[5] == closed_evidence  # closed again after the third sync
            assert logged == ["added", "changed", "changed", "changed"]
        else:
            # The connector cannot list a mode-000 directory: the file leaves the index and comes
            # back, and the third sync deletes it again (applied, not a replay).
            assert logged == ["added", "deleted", "restored", "deleted"]
            assert seen[-1][2] is True


async def test_evidence_unknown_known_unknown(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(b): a seam puts regular files on a synthetic ``cifs`` mount while ``untrusted`` is set."""
    root = open_root
    path = _tree(root)
    ext = file_id(path)
    untrusted = [False]
    real_mount_id, real_mountinfo = local_proc.mount_id, local_proc.mountinfo

    def mount_id(fd: int) -> int | None:
        if untrusted[0] and stat.S_ISREG(os.fstat(fd).st_mode):
            return SYNTHETIC_MOUNT
        return real_mount_id(fd)

    def mountinfo() -> str | None:
        text = real_mountinfo()
        line = f"{SYNTHETIC_MOUNT} 1 0:97 / /synthetic rw,relatime - cifs synthetic rw\n"
        return None if text is None else text + line

    monkeypatch.setattr(local_proc, "mount_id", mount_id)
    monkeypatch.setattr(local_proc, "mountinfo", mountinfo)
    async with files_rig(engine_url, root, monkeypatch) as rig:
        await rig.sync()
        statuses = []
        for flag in (True, False, True):
            untrusted[0] = flag
            await rig.sync()
            statuses.append((await rig.evidence_rows(ext))[-1][0])
        assert await replayed(rig) == 0
        assert await kinds(rig, ext) == ["added", "changed", "changed", "changed"]
        assert statuses[0] == statuses[2] != statuses[1]
        assert statuses[1] == "known"
        status, principals = await rig.current_evidence(ext)
        assert status != "known"
        assert principals == []
        assert not any(p.startswith(f"fs:uid/{HOST}") for p in principals)


class _IdMap:
    """A local-backend seam that reports ``new`` as the file id ``old`` everywhere (listing,
    ``stat_path``, reads and access reads), as a reused inode would be."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pairs: dict[int, int] = {}  # real id -> reported id
        self._patch(monkeypatch)

    def _shown(self, entry: Entry) -> Entry:
        return replace(entry, file_id=self.pairs.get(entry.file_id, entry.file_id))

    def _real(self, file_id: int) -> int:
        back = {shown: real for real, shown in self.pairs.items()}
        return back.get(file_id, file_id)

    def _patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        listing, stat_path = LocalBackend.list_directory, LocalBackend.stat_path
        read_file, access = LocalBackend.read_file, LocalBackend.access
        seam = self

        async def listed(self: LocalBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
            return tuple(seam._shown(e) for e in await listing(self, path))

        async def stated(self: LocalBackend, path: tuple[str, ...]) -> Entry:
            return seam._shown(await stat_path(self, path))

        async def read(self: LocalBackend, path: tuple[str, ...], fid: int, limit: int) -> FileRead:
            got = await read_file(self, path, seam._real(fid), limit)
            return replace(got, entry=seam._shown(got.entry))

        async def accessed(self: LocalBackend, path: tuple[str, ...], fid: int) -> ItemAccess:
            return await access(self, path, seam._real(fid))

        monkeypatch.setattr(LocalBackend, "list_directory", listed)
        monkeypatch.setattr(LocalBackend, "stat_path", stated)
        monkeypatch.setattr(LocalBackend, "read_file", read)
        monkeypatch.setattr(LocalBackend, "access", accessed)


async def _deleted_restored_deleted(
    engine_url: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    same_id: Callable[[int, int], None],
) -> None:
    """``same_id(old, new)`` runs once the new file exists, with both real inode numbers."""
    write(root, "keep.txt")  # the root is never empty (the guard)
    path = write(root, "f.txt", b"first")
    old = os.lstat(path).st_ino
    ext = f"fid:{old}"
    async with files_rig(engine_url, root, monkeypatch) as rig:
        await rig.sync()
        os.unlink(path)
        await rig.sync()
        write(root, "f.txt", b"second")
        same_id(old, os.lstat(path).st_ino)
        await rig.sync()
        assert (await rig.asset(ext))[2] is False  # restored, live again
        assert (await rig.current_revision(ext))[1] == "fetched"
        os.unlink(path)
        await rig.sync()
        assert await kinds(rig, ext) == ["added", "deleted", "restored", "deleted"]
        assert (await rig.asset(ext))[2] is True  # the second deletion was applied
        assert await replayed(rig) == 0


async def test_a_deletion_after_a_restore_through_a_seam(
    engine_url: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(c) with the id-mapping seam: the new file reports the old file's id."""
    seam = _IdMap(monkeypatch)

    def same_id(old: int, new: int) -> None:
        seam.pairs[new] = old

    await _deleted_restored_deleted(engine_url, root, monkeypatch, same_id)


async def test_a_deletion_after_a_restore_with_a_reused_inode(
    engine_url: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(c) without a seam, relying on the kernel to reuse the inode of a deleted file (ext4
    does, ``tmpfs`` does not); skipped, saying so, when it did not."""

    def same_id(old: int, new: int) -> None:
        if new != old:
            pytest.skip("the filesystem did not reuse the deleted file's inode; the seam case runs")

    await _deleted_restored_deleted(engine_url, root, monkeypatch, same_id)


async def test_a_directory_renamed_and_back(
    engine_url: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(d): ``renamed`` twice; the files end at their first paths."""
    first = write(root, "d/a.txt")
    second = write(root, "d/s/b.txt")
    ids = {file_id(first): "d/a.txt", file_id(second): "d/s/b.txt"}
    async with files_rig(engine_url, root, monkeypatch) as rig:
        await rig.sync()
        os.rename(root / "d", root / "e")
        await rig.sync()
        for ext, rel in ids.items():
            assert (await rig.asset(ext))[1] == "e" + rel[1:]
        os.rename(root / "e", root / "d")
        await rig.sync()
        for ext, rel in ids.items():
            assert await kinds(rig, ext) == ["added", "renamed", "renamed"]
            assert (await rig.asset(ext))[1] == rel
        assert await replayed(rig) == 0
