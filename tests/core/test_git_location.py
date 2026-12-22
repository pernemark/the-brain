"""Where mirrors live (M05-7 criterion 10). Synthetic repositories; local transport."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.config import Settings
from brain.core import git_location
from brain.core.connector_errors import MirrorFailed
from brain.core.git_mirror import build_store, open_for_read, store_for_purge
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


# --- M05-9 decision 3: key listing ---------------------------------------------------------------
HEX = "0123456789abcdef"


def _settings(root: Path) -> Settings:
    return Settings.model_validate({"git_mirror_dir": str(root)})


async def _refused(call: object) -> MirrorFailed:
    with pytest.raises(MirrorFailed) as info:
        await call()  # type: ignore[operator]
    return info.value


async def test_keys_lists_mirrors(served: tuple[Path, list[str]], tmp_path: Path) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    store = local_mirrors(SOURCE, root, {URL: repo})
    for key in ("r1", "r2", "a-b_3"):
        await store.sync(key, URL, branches=["main"])
    assert await store.keys() == ("a-b_3", "r1", "r2")
    await store.remove("r2")
    assert await store.keys() == ("a-b_3", "r1")


async def test_keys_includes_leftovers(served: tuple[Path, list[str]], tmp_path: Path) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    folder = root / str(SOURCE)
    folder.mkdir()
    (folder / "r9.lock").write_bytes(b"")
    (folder / f".q-r8-{HEX}.git").mkdir()
    (folder / f".q-r8-{HEX}.git" / "junk").write_bytes(b"x")
    store = local_mirrors(SOURCE, root, {URL: repo})
    assert await store.keys() == ("r8", "r9")
    for key in await store.keys():
        await store.remove(key)
    assert os.listdir(folder) == []
    assert await store.keys() == ()


async def test_keys_ignores_other_names(tmp_path: Path) -> None:
    root = tmp_path / "mirrors"
    folder = root / str(SOURCE)
    folder.mkdir(parents=True)
    for name in ("README", ".home", "r1.git.bak", "r1.lock.tmp"):
        (folder / name).write_bytes(b"x")
    for name in ("Upper.git", "-x.git", f".x-r1-{HEX}.git"):
        (folder / name).mkdir()
    (folder / "Upper.lock").mkdir()
    store = local_mirrors(SOURCE, root, {})
    assert await store.keys() == ()


async def test_keys_refuses_symlinked_mirror(
    served: tuple[Path, list[str]], tmp_path: Path
) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    folder = root / str(SOURCE)
    folder.mkdir()
    os.symlink(repo, folder / "r5.git")
    store = local_mirrors(SOURCE, root, {})
    error = await _refused(store.keys)
    assert error.reason == "storage"
    assert str(error) == "the Git mirror storage is not usable"
    os.unlink(folder / "r5.git")
    (folder / "r6.git").write_bytes(b"x")
    error = await _refused(store.keys)
    assert error.reason == "storage"
    for text in (str(error), repr(error)):
        assert "r6" not in text
        assert str(root) not in text


async def test_keys_refuses_symlinked_source_dir(
    served: tuple[Path, list[str]], tmp_path: Path
) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    await local_mirrors(OTHER_SOURCE, root, {URL: repo}).sync("r1", URL, branches=["main"])
    os.symlink(root / str(OTHER_SOURCE), root / str(SOURCE))
    stores = (local_mirrors(SOURCE, root, {}), store_for_purge(_settings(root), SOURCE))
    for store in stores:
        assert (await _refused(store.keys)).reason == "storage"
    os.unlink(root / str(SOURCE))
    (root / str(SOURCE)).write_bytes(b"x")
    for store in stores:
        assert (await _refused(store.keys)).reason == "storage"


async def test_keys_odd_leftovers_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "mirrors"
    folder = root / str(SOURCE)
    folder.mkdir(parents=True)
    (folder / "r7.lock").mkdir()
    (folder / f".n-r6-{HEX}.git").write_bytes(b"x")
    store = local_mirrors(SOURCE, root, {})
    assert await store.keys() == ("r6", "r7")
    assert (await _refused(lambda: store.remove("r7"))).reason == "storage"
    assert (folder / "r7.lock").is_dir()
    await store.remove("r6")
    assert sorted(os.listdir(folder)) == ["r7.lock"]


async def test_keys_one_source_only(served: tuple[Path, list[str]], tmp_path: Path) -> None:
    repo, _ = served
    root = tmp_path / "mirrors"
    await local_mirrors(SOURCE, root, {URL: repo}).sync("a1", URL, branches=["main"])
    await local_mirrors(OTHER_SOURCE, root, {URL: repo}).sync("b1", URL, branches=["main"])
    (root / "c1.git").mkdir()  # a name at the root is never a key of a source
    for source, expected in ((SOURCE, ("a1",)), (OTHER_SOURCE, ("b1",))):
        assert await local_mirrors(source, root, {}).keys() == expected
        assert await store_for_purge(_settings(root), source).keys() == expected


async def test_keys_absent_source(tmp_path: Path) -> None:
    root = tmp_path / "mirrors"
    root.mkdir()
    assert await local_mirrors(SOURCE, root, {}).keys() == ()
    assert await store_for_purge(_settings(root), SOURCE).keys() == ()
    assert os.listdir(root) == []
    missing = local_mirrors(SOURCE, tmp_path / "missing", {})
    assert (await _refused(missing.keys)).reason == "storage"


async def test_keys_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "mirrors"
    folder = root / str(SOURCE)
    folder.mkdir(parents=True)
    store = local_mirrors(SOURCE, root, {})
    monkeypatch.setattr(git_location, "MAX_KEYS", 3)
    for name in ("r1.lock", "r2.lock", "README"):
        (folder / name).write_bytes(b"")
    assert await store.keys() == ("r1", "r2")
    (folder / "IGNORED").write_bytes(b"")
    assert (await _refused(store.keys)).reason == "too_many"
    for index in range(6):
        (folder / f"x{index}.lock").write_bytes(b"")
    scanned: list[int] = []
    real = os.scandir

    class Spy:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def __enter__(self) -> Spy:
            self._inner.__enter__()  # type: ignore[attr-defined]
            return self

        def __exit__(self, *args: object) -> None:
            self._inner.__exit__(*args)  # type: ignore[attr-defined]

        def __iter__(self) -> Spy:
            return self

        def __next__(self) -> object:
            item = next(self._inner)  # type: ignore[call-overload]
            scanned.append(1)
            return item

    def spy(path: object) -> Spy:
        return Spy(real(path))  # type: ignore[call-overload]

    assert len(os.listdir(folder)) == 10
    monkeypatch.setattr(os, "scandir", spy)
    assert (await _refused(store.keys)).reason == "too_many"
    assert len(scanned) == 4
