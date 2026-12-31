"""A mirror after a ``git update-ref`` that was killed (M12-114 criteria 1 to 3): real ``git``,
synthetic repositories.

``git`` takes a lock file beside each ref it moves, ``HEAD.lock`` with the branch of ``HEAD`` and
``packed-refs.lock`` for a deletion. It then renames the lock file of each ref that is created or
moved into place, in the order given, and only then deletes. A kill between two of these file
operations leaves a state that :func:`_operations` rebuilds from the one in which every lock is
held."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import trustme

from brain.core.connector_errors import MirrorFailed
from brain.core.git_mirror import MirrorStore
from brain.testing.fake_git import local_mirrors
from tests.core.git_history_support import HISTORY, SYNCED, History
from tests.core.git_support import SOURCE, ca, git  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
ROOT = Path(__file__).parents[2]
MAIN = "refs/heads/main"
URL = "https://git.test/org/repo.git"
Operation = Callable[[Path], None]


@pytest.fixture
def rig(ca: trustme.CA, tmp_path: Path) -> Iterator[History]:  # noqa: F811
    with History(tmp_path).serving(ca) as served:
        yield served


def _store(rig: History, lock_timeout: float = 30) -> MirrorStore:
    return local_mirrors(SOURCE, rig.root, {URL: rig.repo}, git_lock_timeout_seconds=lock_timeout)


async def _sync(store: MirrorStore, branch: str = "main") -> str | None:
    return (await store.sync("r1", URL, branches=[branch], require_related=True))[branch]


def _killed(rig: History, *args: str) -> None:
    command = [sys.executable, "-m", "tests.core.git_history_kill", str(rig.root), str(rig.repo)]
    done = subprocess.run([*command, *args], cwd=ROOT, capture_output=True, check=False)
    assert done.returncode == -signal.SIGKILL, done.stderr


def _locks(mirror: Path) -> list[str]:
    return sorted(str(path.relative_to(mirror)) for path in mirror.rglob("*.lock"))


def _rename(ref: str) -> Operation:
    return lambda mirror: os.replace(mirror / f"{ref}.lock", mirror / ref)


def _unlink(name: str) -> Operation:
    return lambda mirror: (mirror / name).unlink()


def _operations(transaction: bytes) -> list[Operation]:
    lines = transaction.decode("ascii").splitlines()[1:-2]
    words = [line.split(" ") for line in lines]
    operations = [_rename(ref) for verb, ref, *_ in words if verb != "delete"]
    for verb, ref, *_ in words:
        if verb == "delete":
            operations += [_unlink(ref), _unlink(f"{ref}.lock")]
    return operations


def _named(refs: dict[str, str]) -> dict[str, str]:
    """The refs with the history's name left out."""
    return {HISTORY if ref.startswith(HISTORY) else ref: sha for ref, sha in refs.items()}


async def _rewrite(rig: History) -> None:
    rig.point(rig.git("rev-parse", "main~1"))
    await rig.push()


async def _prepare(rig: History, case: str) -> str:
    """The mirror and the repository before the sync that is killed; the branch it syncs."""
    await rig.build()
    store = _store(rig)
    await _sync(store)
    if case == "push":
        await rig.push()
    elif case == "rewrite":
        await _rewrite(rig)
    elif case == "new_branch":
        rig.point(rig.git("rev-parse", "main"), "other")
        await rig.push(branch="other")
        return "other"
    else:
        tip = rig.git("rev-parse", "main")
        rig.git("update-ref", "-d", MAIN)
        if case == "branch_back":
            await _sync(store)
            assert "refs/brain/previous/0" in rig.refs()
            rig.point(tip)
    return "main"


@pytest.mark.parametrize("case", ["push", "rewrite", "deleted", "branch_back", "new_branch"])
async def test_a_killed_update_ref(rig: History, case: str) -> None:
    """Criterion 1. Red on main: the first state already ends every later sync."""
    branch = await _prepare(rig, case)
    store = _store(rig)
    before = rig.refs()
    old_name = rig.names()
    pre = rig.tmp / "pre"
    shutil.copytree(rig.mirror, pre, symlinks=True)
    head = await _sync(store, branch)
    undisturbed = _named(rig.refs())
    shutil.rmtree(rig.mirror)
    shutil.copytree(pre, rig.mirror, symlinks=True)

    _killed(rig, "in", branch)
    assert _locks(rig.mirror), "no lock file is held at this point"
    assert rig.refs() == before
    operations = _operations((rig.root / "transaction").read_bytes())
    state = rig.tmp / "state"
    shutil.copytree(rig.mirror, state, symlinks=True)
    for done in range(len(operations) + 1):
        shutil.rmtree(rig.mirror)
        shutil.copytree(state, rig.mirror, symlinks=True)
        for operation in operations[:done]:
            operation(rig.mirror)
        assert await _sync(store, branch) == head, done
        assert _locks(rig.mirror) == [], done
        after = _named(rig.refs())
        if case == "branch_back":
            # Deletions come last, so a kill can leave the former head below ``previous/``. It
            # stays until the key is emptied again (``git_ancestry``), with or without locks.
            after.pop("refs/brain/previous/0", None)
        assert after == undisturbed, done
        if head is not None:
            (name,) = rig.names()
            assert await rig.name(head) == name, done
            kept = case in ("push", "new_branch") and done in (0, len(operations))
            assert (old_name == [name]) == kept, done


async def test_a_killed_first_sync(rig: History) -> None:
    """Criterion 1: a first sync writes into a temporary repository, which the next removes."""
    await rig.build()
    _killed(rig, "in")
    assert not rig.mirror.exists()
    assert list(rig.mirror.parent.glob(".n-r1-*/refs/**/*.lock"))
    head = await _sync(_store(rig))
    assert head is not None
    (name,) = rig.names()
    assert rig.refs() == {MAIN: head, SYNCED: head, HISTORY + name: head}
    assert sorted(path.name for path in rig.mirror.parent.iterdir()) == ["r1.git", "r1.lock"]


async def test_an_update_ref_that_goes_on(rig: History) -> None:
    """Criterion 2: the process inherits the mirror's lock, so its files are not taken."""
    await rig.build()
    await _sync(_store(rig))
    name = rig.names()[0]
    (first,) = await rig.push()
    before = rig.refs()
    gate = rig.tmp / "gate"
    try:
        _killed(rig, "orphan", "main", str(gate))
        locks = _locks(rig.mirror)
        assert "refs/brain/synced.lock" in locks
        (second,) = await rig.push()
        with pytest.raises(MirrorFailed) as info:
            await _sync(_store(rig, 0.5))
        assert info.value.reason == "busy"
        assert _locks(rig.mirror) == locks
        assert rig.refs() == before
        gate.touch()
        async with asyncio.timeout(30):
            assert await _sync(_store(rig)) == second
    finally:
        gate.touch()
    assert first != second
    assert _locks(rig.mirror) == []
    assert rig.refs() == {MAIN: second, SYNCED: second, HISTORY + name: second}


async def test_only_the_lock_files_of_the_refs_go(rig: History) -> None:
    """Criterion 3."""
    tip = (await rig.build())[-1]
    store = _store(rig)
    await _sync(store)
    mirror = rig.mirror
    outside = rig.tmp / "outside"
    outside.mkdir()
    (outside / "kept.lock").write_text("synthetic")
    stale = [
        mirror / "HEAD.lock",
        mirror / "packed-refs.lock",
        mirror / "refs" / "heads" / "main.lock",
        mirror / "refs" / "brain" / "history" / "other.lock",
        mirror / "refs" / "heads" / "deep" / "x.lock",
    ]
    kept = [
        mirror.parent / "r2.git" / "refs" / "heads" / "main.lock",
        mirror.parent / "r2.git" / "HEAD.lock",
        mirror / "config.lock",
        mirror / "other.lock",
        mirror / "objects" / "x.lock",
        mirror / "info" / "packed-refs.lock",
        mirror / "packed-refs.new",
        mirror / "refs" / "heads" / "lockfile",
        mirror / "refs" / "heads" / "main.lock.not",
        mirror / "refs" / "heads" / "alock",
    ]
    for path in (*stale, *kept):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{tip}\n")
    link = mirror / "refs" / "heads" / "linked.lock"
    link.symlink_to(outside / "kept.lock")
    folder = mirror / "refs" / "linked"
    folder.symlink_to(outside, target_is_directory=True)
    (mirror / "refs" / "heads" / "folder.lock").mkdir()
    store._ready().location.unlock_refs("r1")
    assert [path for path in stale if path.exists()] == []
    assert [path for path in kept if not path.exists()] == []
    assert link.is_symlink()
    assert folder.is_symlink()
    assert (outside / "kept.lock").read_text() == "synthetic"
    assert (mirror / "refs" / "heads" / "folder.lock").is_dir()
    assert (mirror.parent / "r1.lock").exists()


async def test_a_link_in_the_place_of_a_lock_file_stays(rig: History) -> None:
    await rig.build()
    store = _store(rig)
    await _sync(store)
    await rig.push()
    before = rig.refs()
    link = rig.mirror / "refs" / "heads" / "main.lock"
    link.symlink_to(rig.tmp / "nothing")
    with pytest.raises(MirrorFailed):
        await _sync(store)
    assert link.is_symlink()
    assert not (rig.tmp / "nothing").exists()
    assert rig.refs() == before


@pytest.mark.parametrize("case", ["file", "listing", "refs_is_a_link"])
async def test_a_lock_file_that_cannot_be_removed(
    rig: History, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.build()
    store = _store(rig)
    await _sync(store)
    await rig.push()
    before = rig.refs()
    lock = rig.mirror / "refs" / "heads" / "main.lock"
    lock.touch()
    real_unlink, real_scandir = os.unlink, os.scandir
    with monkeypatch.context() as patched:
        if case == "file":

            def unlink(path: str | Path) -> None:
                if Path(path) == lock:
                    raise PermissionError
                real_unlink(path)

            patched.setattr(os, "unlink", unlink)
        elif case == "listing":

            def scandir(path: str | Path) -> object:
                if Path(path) == lock.parent:
                    raise PermissionError
                return real_scandir(path)

            patched.setattr(os, "scandir", scandir)
        else:
            (rig.mirror / "refs").rename(rig.tmp / "refs")
            (rig.mirror / "refs").symlink_to(rig.tmp / "refs", target_is_directory=True)
        with pytest.raises(MirrorFailed) as info:
            await _sync(store)
        assert info.value.reason == "storage"
    assert lock.exists()
    if case != "refs_is_a_link":
        assert rig.refs() == before
