"""M05-21 criterion 10: at most 100 changes of a batch come from Git lists, so that what an attempt
reads again after a rate limit fits one budget; a batch holds 500 changes of every kind as before.
Real mirror store over its local transport; synthetic data only."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from brain.connectors.github import CHANGES_PER_BATCH, changes_pass
from brain.connectors.github.changes_pass import GIT_CHANGES_PER_BATCH
from brain.core.connector_api import Change, Checkpoint
from brain.testing.fake_git import Content, add_commits
from tests.connectors.github.git_support import (
    drain,
    git,  # noqa: F401
    git_url,
    name_of,
    repository,
)
from tests.connectors.github.test_change_keys import REPO, file_id, is_git, with_threads

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{REPO}"
THREADS = [f"{ITEM}/issue/1", f"{ITEM}/pull/2"]
FILES: dict[bytes, Content] = {f"f{n:03d}.md".encode(): f"{n}\n".encode() for n in range(249)}


def ids(changes: Sequence[Change]) -> list[str]:
    return [change.external_id for change in changes]


async def test_a_list_of_250(tmp_path: Path) -> None:
    """Mutations: no bound on Git changes; the bound on every kind, or on the threads."""
    assert (GIT_CHANGES_PER_BATCH, CHANGES_PER_BATCH) == (100, 500)
    (head,) = await repository(tmp_path / f"{REPO}.git", [FILES])
    built = with_threads(tmp_path)
    synced, *batches = await drain(built.connector, built.source)
    assert ids(synced.changes) == [ITEM]  # the batch that synced ends there (M05-11)
    assert synced.next_checkpoint == Checkpoint(f"v3:git:{REPO}:-:{head}:0")
    assert [sum(map(is_git, batch.changes)) for batch in batches] == [100, 100, 50]
    assert [batch.next_checkpoint.value for batch in batches] == [
        f"v3:git:{REPO}:-:{head}:100",
        f"v3:git:{REPO}:-:{head}:200",
        "v3:start",
    ]
    assert ids(batches[2].changes)[50:] == THREADS
    listed = [name for batch in batches for name in ids(batch.changes)]
    assert listed == [*map(file_id, sorted(FILES)), f"{ITEM}/commit/{head}", *THREADS]


async def test_the_same_changes_as_in_one_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changes, keys and order: only the ends of the batches differ from a bound of 500."""
    path = tmp_path / f"{REPO}.git"
    (first,) = await repository(path, [FILES])
    edited: dict[bytes, Content] = dict.fromkeys(sorted(FILES)[:150], b"edited\n")
    gone: dict[bytes, Content | None] = dict.fromkeys(sorted(FILES)[150:])
    built = with_threads(tmp_path)
    await drain(built.connector, built.source)
    (head,) = await add_commits(path, [{**edited, **gone}])
    await built.store.sync(f"r{REPO}", git_url(name_of(REPO)), branches=["main"])
    at = f"v3:git:{REPO}:{first}:{head}:0"
    parts = await drain(built.connector, built.source, at)
    monkeypatch.setattr(changes_pass, "GIT_CHANGES_PER_BATCH", 500)
    (whole,) = await drain(built.connector, built.source, at)
    assert [len(batch.changes) for batch in parts] == [100, 100, 52]
    assert tuple(change for batch in parts for change in batch.changes) == whole.changes


@pytest.mark.parametrize("done", [1, 130, 249, 250])
async def test_a_checkpoint_in_the_middle_of_a_list(tmp_path: Path, done: int) -> None:
    """A batch of up to 500 could end at any entry: the list goes on after it."""
    (head,) = await repository(tmp_path / f"{REPO}.git", [FILES])
    built = with_threads(tmp_path)
    await drain(built.connector, built.source)
    batches = await drain(built.connector, built.source, f"v3:git:{REPO}:-:{head}:{done}")
    listed = [name for batch in batches for name in ids(batch.changes)]
    every = [*map(file_id, sorted(FILES)), f"{ITEM}/commit/{head}", *THREADS]
    assert listed == every[done:]
    left = 250 - done
    counts = [sum(map(is_git, batch.changes)) for batch in batches]
    assert counts == ([100] * (left // 100) + [left % 100] if left % 100 or not left else [])


async def test_threads_follow_a_full_git_part(tmp_path: Path) -> None:
    """A list that ends at the bound: the bound is on what comes from Git lists alone."""
    files = dict(sorted(FILES.items())[:99])
    await repository(tmp_path / f"{REPO}.git", [files])
    built = with_threads(tmp_path)
    _, batch = await drain(built.connector, built.source)
    assert sum(map(is_git, batch.changes)) == 100
    assert ids(batch.changes)[100:] == THREADS
    assert batch.complete
