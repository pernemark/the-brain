"""Where mirrors live (M05-7 criterion 10). Synthetic repositories; local transport."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.config import Settings
from brain.core.connector_errors import MirrorFailed
from brain.core.git_mirror import build_store, open_for_read
from brain.testing.fake_git import LocalRemote, local_mirrors, make_repository
from tests.core.git_support import OTHER_SOURCE, SOURCE, git  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
URL = "https://git.test/org/repo.git"


@pytest.fixture
async def served(tmp_path: Path) -> tuple[Path, list[str]]:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "mirrors"
    root.mkdir()
    return repo, ids


def _leftovers(root: Path) -> list[str]:
    folder = root / str(SOURCE)
    return sorted(name for name in os.listdir(folder) if name.startswith("."))


async def test_path_and_remove(served: tuple[Path, list[str]], tmp_path: Path) -> None:
    repo, ids = served
    root = tmp_path / "mirrors"
    store = local_mirrors(SOURCE, root, {URL: repo})
    assert await store.sync("r1", URL, branches=["main"]) == {"main": ids[0]}
    mirror = root / str(SOURCE) / "r1.git"
    assert mirror.is_dir()
    assert (mirror / "objects").is_dir()
    assert (root / str(SOURCE) / "r1.lock").is_file()
    assert _leftovers(root) == []
    assert b"git.test" not in (mirror / "config").read_bytes()  # no URL in the mirror's config
    await store.remove("r1")
    assert not mirror.exists()
    assert not (root / str(SOURCE) / "r1.lock").exists()
    assert await store.open("r1") is None
    await store.remove("r1")  # removing a missing mirror is fine


async def test_other_source_cannot_open(served: tuple[Path, list[str]], tmp_path: Path) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    await local_mirrors(SOURCE, root, {URL: repo}).sync("r1", URL, branches=["main"])
    other = local_mirrors(OTHER_SOURCE, root, {URL: repo})
    assert await other.open("r1") is None
    await other.remove("r1")
    assert (root / str(SOURCE) / "r1.git").is_dir()
    settings = Settings.model_validate({"git_mirror_dir": str(root)})
    assert await open_for_read(settings, OTHER_SOURCE, "r1") is None


async def test_symlinks_refused(served: tuple[Path, list[str]], tmp_path: Path) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # A symlink at the source's directory.
    os.symlink(elsewhere, root / str(SOURCE))
    store = local_mirrors(SOURCE, root, {URL: repo})
    for call in (
        lambda: store.open("r1"),
        lambda: store.sync("r1", URL, branches=["main"]),
        lambda: store.remove("r1"),
    ):
        with pytest.raises(MirrorFailed) as info:
            await call()
        assert info.value.reason == "storage"
    assert list(elsewhere.iterdir()) == []
    os.unlink(root / str(SOURCE))
    # A symlink at the mirror path, pointing at a real repository.
    (root / str(SOURCE)).mkdir()
    os.symlink(repo, root / str(SOURCE) / "r1.git")
    for call in (lambda: store.open("r1"), lambda: store.sync("r1", URL, branches=["main"])):
        with pytest.raises(MirrorFailed) as info:
            await call()
        assert info.value.reason == "storage"
    # A file at the mirror path.
    os.unlink(root / str(SOURCE) / "r1.git")
    (root / str(SOURCE) / "r1.git").write_bytes(b"x")
    with pytest.raises(MirrorFailed) as info:
        await store.open("r1")
    assert info.value.reason == "storage"


async def test_root_must_exist_and_be_a_directory(tmp_path: Path) -> None:
    store = local_mirrors(SOURCE, tmp_path / "missing", {})
    with pytest.raises(MirrorFailed) as info:
        await store.open("r1")
    assert info.value.reason == "storage"
    os.symlink(tmp_path, tmp_path / "link")
    # A symlinked root is resolved once, at configuration; below it nothing may be a link.
    store = local_mirrors(SOURCE, tmp_path / "link", {})
    assert await store.open("r1") is None


async def test_failed_first_sync_leaves_nothing(tmp_path: Path) -> None:
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    root = tmp_path / "mirrors"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: not_a_repo})
    with pytest.raises(MirrorFailed):
        await store.sync("r1", URL, branches=["main"])
    assert not (root / str(SOURCE) / "r1.git").exists()
    assert _leftovers(root) == []


async def test_leftovers_of_a_crashed_sync_are_removed(
    served: tuple[Path, list[str]], tmp_path: Path
) -> None:
    repo, ids = served
    root = tmp_path / "mirrors"
    folder = root / str(SOURCE)
    folder.mkdir()
    for name in (".q-r1-0123456789abcdef.git", ".n-r1-0123456789abcdef.git"):
        (folder / name).mkdir()
        (folder / name / "junk").write_bytes(b"x")
    (folder / ".q-r2-0123456789abcdef.git").mkdir()  # another key's: left alone
    store = local_mirrors(SOURCE, root, {URL: repo})
    assert await store.sync("r1", URL, branches=["main"]) == {"main": ids[0]}
    assert _leftovers(root) == [".q-r2-0123456789abcdef.git"]


async def test_unset_root_is_unavailable() -> None:
    store = build_store(Settings(), SOURCE, LocalRemote({}))
    with pytest.raises(MirrorFailed) as info:
        await store.open("r1")
    assert info.value.reason == "unavailable"
