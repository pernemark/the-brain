"""The archive of a repository, on real Git mirrors (M08-5 criterion 2). Synthetic data only."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.config import Settings
from brain.core.connector_errors import MirrorFailed
from brain.core.git_mirror import Mirror, open_for_read
from brain.search import code_items_policy as items
from brain.search.code_archive import write_archive
from brain.search.code_items_policy import CodeFile
from brain.testing import fake_git
from tests.search.code_support import blob_sha

pytestmark = pytest.mark.anyio

ID = UUID(int=1)
LIMIT = 1000
FILES: dict[bytes, bytes] = {
    b"README.md": b"synthetic readme\n",
    b"src/a b.py": b"x = 1\n",
    "src/åäö/日本語.txt".encode(): "text å\n".encode(),
    b"/".join([b"d" * 200] * 4) + b"/long.txt": b"deep\n",
    b"empty": b"",
    b"block": b"b" * 512,
    b"PK\x03\x04zip": b"not a zip archive\n",
}


async def mirror_of(tmp_path: Path, files: dict[bytes, bytes]) -> Mirror:
    source = uuid4()
    root = tmp_path / "mirrors"
    root.mkdir(mode=0o700)
    path = tmp_path / "repo.git"
    await fake_git.make_repository(path, [files])
    url = "https://git.example.test/a/b.git"
    await fake_git.local_mirrors(source, root, {url: path}).sync("r1", url, branches=["main"])
    found = await open_for_read(Settings(git_mirror_dir=root), source, "r1")
    assert found is not None
    return found


def listed(files: dict[bytes, bytes]) -> list[CodeFile]:
    return items.in_order(
        CodeFile(items.escape(path), path.decode(), blob_sha(content), ID, ID, len(content))
        for path, content in files.items()
    )


async def archived(
    mirror: Mirror, files: list[CodeFile], limit: int = LIMIT
) -> tuple[bytes, list[CodeFile]]:
    out = io.BytesIO()
    held = await write_archive(mirror, files, out, limit)
    return out.getvalue(), held


async def test_the_archive_is_the_blobs_of_the_revisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mirror = await mirror_of(tmp_path, FILES)
    files = listed(FILES)
    for name in ("read_path", "head", "tree", "log", "commit", "changes", "synced"):

        async def refuse(*args: Any, **values: Any) -> Any:
            raise AssertionError("the mirror was read other than by a blob id")

        monkeypatch.setattr(Mirror, name, refuse)
    data, held = await archived(mirror, files)
    assert held == files == items.planned(files, LIMIT)
    assert data == (await archived(mirror, files))[0]
    assert len(data) <= items.ARCHIVE_OVERHEAD + sum(
        items.entry_bytes(file.name, file.size or 0) for file in files
    )
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members = archive.getmembers()
        assert [member.name for member in members] == [file.name for file in files]
        for member, file in zip(members, files, strict=True):
            assert member.isreg()
            assert (member.mode, member.mtime, member.uid, member.gid) == (0o644, 0, 0, 0)
            taken = archive.extractfile(member)
            assert taken is not None
            assert taken.read() == await mirror.blob(file.blob_sha, max_bytes=LIMIT)


async def test_the_first_bytes_are_never_a_path_of_the_repository(tmp_path: Path) -> None:
    """The indexer reads the archive type from them: ``PK\\x03\\x04`` would be a zip archive."""
    files = {b"PK\x03\x04zip": b"not a zip archive\n"}
    data, _ = await archived(await mirror_of(tmp_path, files), listed(files))
    assert data.startswith(b"././@PaxHeader\x00")


async def test_large_and_missing_blobs_are_left_out(tmp_path: Path) -> None:
    present = {b"a": b"aaa", b"big": b"b" * (LIMIT + 1), b"fits": b"f" * LIMIT, b"z": b"zz"}
    mirror = await mirror_of(tmp_path, present)
    files = listed({**present, b"gone": b"never pushed"})
    unknown = [CodeFile(f.escaped, f.name, f.blob_sha, ID, ID, None) for f in files]
    for given in (files, unknown):
        _, held = await archived(mirror, given)
        assert [file.name for file in held] == ["a", "fits", "z"]


async def test_the_archive_ends_at_its_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {b"a": b"a" * 600, b"b": b"b" * 600, b"c": b"c"}
    mirror = await mirror_of(tmp_path, files)
    room = items.ARCHIVE_OVERHEAD + items.entry_bytes("a", 600) + 10
    monkeypatch.setattr(items, "MAX_ARCHIVE_BYTES", room)
    data, held = await archived(mirror, listed(files))
    assert [file.name for file in held] == ["a"]
    assert held == items.planned(listed(files), LIMIT)
    assert len(data) <= room


async def test_another_mirror_failure_is_not_a_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mirror = await mirror_of(tmp_path, FILES)

    async def fail(*args: Any, **values: Any) -> bytes:
        raise MirrorFailed("integrity")

    monkeypatch.setattr(Mirror, "blob", fail)
    with pytest.raises(MirrorFailed):
        await archived(mirror, listed(FILES))
