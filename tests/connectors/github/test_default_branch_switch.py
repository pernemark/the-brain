"""M05-15: after a default-branch switch, in either direction, a pass lists from the last synced
head (criteria 1 to 4). ``main`` is the work file's ``A`` and ``dev`` its ``B``; ``dev`` is
branched from ``main``, so their histories are related. Criteria 1 and 2 run through the engine
on real PostgreSQL. Synthetic data only."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import Change, ChangeBatch
from brain.testing import services
from brain.testing.fake_git import Content, add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.github.cycle_support import REPO, Cycle, cycle
from tests.connectors.github.git_support import (
    GitRig,
    SyncRecorder,
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    repository,
    served,
)
from tests.connectors.github.sync_support import record

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

A = paths.file_id(REPO, b"a.txt")
B = paths.file_id(REPO, b"b.txt")
BOTH = paths.file_id(REPO, b"both.txt")
ON_MAIN: dict[bytes, Content] = {b"a.txt": b"a\n", b"both.txt": b"of A\n"}
ON_DEV: dict[bytes, Content] = {b"a.txt": None, b"b.txt": b"b\n", b"both.txt": b"of B\n"}


def bare(path: Path, *args: str) -> None:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(path), "GIT_CONFIG_NOSYSTEM": "1"}
    command = ["/usr/bin/git", f"--git-dir={path}", *args]
    subprocess.run(command, env=env, capture_output=True, check=True)


async def two_branches(path: Path) -> tuple[str, str]:
    """The heads of ``main`` and of ``dev``, one commit on top of it."""
    (main,) = await repository(path, [ON_MAIN])
    bare(path, "update-ref", "refs/heads/dev", main)
    (dev,) = await add_commits(path, [ON_DEV], branch="dev")
    return main, dev


def flat(batches: list[ChangeBatch]) -> list[Change]:
    return [change for batch in batches for change in batch.changes]


def files(changes: list[Change]) -> dict[str, str]:
    """The kind of each file change, by external id."""
    found = [c for c in changes if c.external_id in (A, B, BOTH)]
    assert len(found) == len({c.external_id for c in found}), found
    return {c.external_id: c.kind for c in found}


# Criteria 1 and 2: through the engine.


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def built(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Cycle]:
    async with cycle(engine_url, tmp_path, monkeypatch) as made:
        yield made


async def logged(built: Cycle, external_id: str) -> list[str]:
    """The asset's change keys, none before it has an asset."""
    found = await built.rig.rows(
        "SELECT 1 FROM assets WHERE source_id = %s AND external_id = %s",
        built.rig.source_id,
        external_id,
    )
    return await built.keys(external_id) if found else []


async def switch(built: Cycle, branch: str, *, replayed: int = 0) -> list[Change]:
    """One engine sync after the default branch is ``branch``: every Git change is applied under
    a key the item had not logged, and the run counts ``replayed`` changes."""
    built.default_branch(branch)
    before = {external_id: await logged(built, external_id) for external_id in (A, B, BOTH)}
    built.spied.reported.clear()
    await built.rig.sync()
    reported = list(built.spied.reported)
    for change in reported:
        if change.external_id != f"repo/{REPO}":
            keys = await built.keys(change.external_id)
            assert keys[-1] == change.change_key
            assert keys.count(change.change_key) == 1
    for external_id in files(reported):
        assert len(await built.keys(external_id)) == len(before[external_id]) + 1
    counts: dict[str, Any] = await built.rig.one(
        "SELECT counts FROM sync_runs WHERE source_id = %s ORDER BY started_at DESC LIMIT 1",
        built.rig.source_id,
    )
    assert counts.get("replayed", 0) == replayed, counts
    return reported


async def test_switch_away_and_back(built: Cycle) -> None:
    await two_branches(built.remote)
    await built.rig.sync()
    assert await built.holds(BOTH, b"of A\n")

    away = await switch(built, "dev")
    assert files(away) == {A: "deleted", B: "added", BOTH: "added"}
    assert await built.deleted(A)
    assert not await built.deleted(B)
    assert await built.holds(B, b"b\n")
    assert await built.holds(BOTH, b"of B\n")

    # The one replay is the repository item: its key is a hash of its state (M05-3), which is
    # the first pass's again. No Git change is replayed.
    back = await switch(built, "main", replayed=1)
    assert files(back) == {A: "added", B: "deleted", BOTH: "added"}
    assert await built.deleted(B)
    assert not await built.deleted(A)
    assert await built.holds(A, b"a\n")
    assert await built.holds(BOTH, b"of A\n")


# Criteria 3 and 4: the connector and the real mirror store.


def rig(tmp_path: Path, branch: str, source_id: Any) -> GitRig:
    value = record(REPO, default_branch=branch)
    remotes = {git_url(name_of(REPO)): tmp_path / f"{REPO}.git"}
    return git_run(tmp_path, served(value), remotes, source_id=source_id)


async def test_mirror_without_a_synced_ref(tmp_path: Path) -> None:
    """A mirror synced before M05-14: ``old`` is the branch's head, so on the way back to a
    branch the mirror still holds nothing is listed (as before), and a moved branch is listed
    from its own former head."""
    path = tmp_path / f"{REPO}.git"
    main, _ = await two_branches(path)
    source_id = uuid4()
    for branch in ("main", "dev"):
        built = rig(tmp_path, branch, source_id)
        await drain(built.connector, built.source)
    mirror = built.root / str(source_id) / f"r{REPO}.git"
    bare(mirror, "update-ref", "-d", "refs/brain/synced")

    back = rig(tmp_path, "main", source_id)
    assert files(flat(await drain(back.connector, back.source))) == {}

    bare(mirror, "update-ref", "-d", "refs/brain/synced")
    (moved,) = await add_commits(path, [{b"a.txt": b"moved\n"}])
    batches = await drain(back.connector, back.source)
    assert batches[0].next_checkpoint.value == f"v3:git:{REPO}:{main}:{moved}:0"
    assert files(flat(batches)) == {A: "added"}


async def test_resume_lists_from_the_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / f"{REPO}.git"
    main, dev = await two_branches(path)
    source_id = uuid4()
    for branch in ("main", "dev"):
        built = rig(tmp_path, branch, source_id)
        await drain(built.connector, built.source)

    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    first = rig(tmp_path, "main", source_id)
    synced = await first.connector.changes(first.source, None)  # interrupted after the sync
    assert synced.next_checkpoint.value == f"v3:git:{REPO}:{dev}:{main}:0"
    assert not synced.complete
    assert recorder.keys() == [f"r{REPO}"]

    # the mirror's synced head is now A's: only the checkpoint still names B's
    resumed = rig(tmp_path, "main", source_id)
    batches = await drain(resumed.connector, resumed.source, synced.next_checkpoint.value)
    assert recorder.keys() == [f"r{REPO}"]  # no second sync
    assert files(flat(batches)) == {A: "added", B: "deleted", BOTH: "added"}
