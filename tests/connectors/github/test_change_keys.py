"""M05-12 criteria 1 to 4: Git change keys chained to each item's last key.

Synthetic repositories through the real mirror store's local transport; the API replayed; the
known-items view is the kit's (or a raising one) built for the test source.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import CHANGES_PER_BATCH, change_keys, changes_pass, pass_policy
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import (
    MAX_KEY_BYTES,
    Change,
    ChangeBatch,
    Checkpoint,
    KnownItem,
    KnownItems,
    KnownItemsUnavailable,
    Source,
    text_ok,
)
from brain.core.connector_known import no_known_items
from brain.testing.connector_contract_known import KitView
from brain.testing.fake_git import add_commits
from tests.connectors.github.git_support import (
    GitRig,
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    repository,
    served,
)
from tests.connectors.github.sync_support import record
from tests.connectors.github.thread_support import (
    issue,
    pull,
    pull_in_issues,
    threads,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

REPO = 1001


class Counting(KitView):
    """The kit's view, recording each lookup; ``error`` makes a lookup raise it."""

    def __init__(self, error: Exception | None = None) -> None:
        super().__init__()
        self.lookups: list[tuple[str, ...]] = []
        self.error = error
        self.entries: dict[str, KnownItem] = {}

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]:
        self.lookups.append(external_ids)
        if self.error is not None:
            raise self.error
        fixed = {key: self.entries[key] for key in external_ids if key in self.entries}
        return await super().lookup(external_ids) | fixed


def viewed(source: Source, view: KitView) -> Source:
    return replace(source, known=KnownItems(source.id, view))


def rig(tmp_path: Path, extra: list[Any] | None = None) -> GitRig:
    value = record(REPO)
    exchanges = [*(extra or []), *served(value)]
    remotes = {git_url(name_of(REPO)): tmp_path / f"{REPO}.git"}
    return git_run(tmp_path, exchanges, remotes, source_id=uuid4())


def with_threads(tmp_path: Path) -> GitRig:
    value = record(REPO)
    name = name_of(REPO)
    second = pull(2, REPO, name=name)
    as_issue = pull_in_issues(2, name=name)
    listed = threads(REPO, [issue(1, name=name), as_issue], [second], times=50)
    remotes = {git_url(name_of(REPO)): tmp_path / f"{REPO}.git"}
    return git_run(tmp_path, [*listed, *served(value)], remotes, source_id=uuid4())


def is_git(change: Change) -> bool:
    return "/file/" in change.external_id or "/commit/" in change.external_id


def file_id(path: bytes) -> str:
    return paths.file_id(REPO, path)


def base_of(change: Change, head: str | None) -> str:
    return pass_policy.change_key(change.kind, change.external_id, change.source_revision, head)


def expected(base: str, previous: str | None) -> str:
    text = json.dumps([base, previous], ensure_ascii=True, separators=(",", ":"))
    return "gh2:" + hashlib.sha256(text.encode("ascii")).hexdigest()


# --- criterion 1 -----------------------------------------------------------------------------


@pytest.mark.parametrize("previous", [None, "gh1:" + "1" * 64, "reconcile:synthetic"])
def test_key_form(previous: str | None) -> None:
    base = pass_policy.change_key("added", "repo/1/file/a", "git:" + "a" * 40, "b" * 40)
    key = pass_policy.chained_key(base, previous)
    assert key == expected(base, previous) == pass_policy.chained_key(base, previous)
    assert key != pass_policy.chained_key(base, "other")
    assert key != base
    assert base.startswith("gh1:")
    assert len(key) == 68
    assert text_ok(key, MAX_KEY_BYTES)


@pytest.mark.parametrize("form", ["gone:", "reconcile:", "refused:"])
def test_longest_engine_key_gives_a_valid_key(form: str) -> None:
    previous = form + "\u00e9" * ((2064 - len(form)) // 2)
    assert 2062 <= len(previous.encode()) <= 2064
    key = pass_policy.chained_key("gh1:" + "0" * 64, previous)
    assert key.startswith("gh2:")
    assert len(key) == 68
    assert key.isascii()


# --- criterion 2 -----------------------------------------------------------------------------


async def test_one_lookup_with_exactly_the_git_ids(tmp_path: Path) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n", b"b.md": b"b\n"}])
    built = with_threads(tmp_path)
    view = Counting()
    source = viewed(built.source, view)
    first = await built.connector.changes(source, None)
    assert view.lookups == [(f"repo/{REPO}",)]  # the repository change (M05-16) and the sync
    listed = await built.connector.changes(source, first.next_checkpoint)
    git_ids = [c.external_id for c in listed.changes if is_git(c)]
    assert len(listed.changes) > len(git_ids) == 3  # two threads share the batch
    ids = tuple(c.external_id for c in listed.changes)
    assert view.lookups[1:] == [ids]  # the Git ids and the threads' (M05-17)
    assert all(c.change_key.startswith("gh2:") for c in listed.changes if is_git(c))


async def test_no_lookup_of_threads_without_git_changes(tmp_path: Path) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n"}])
    built = with_threads(tmp_path)
    await drain(built.connector, built.source)
    view = Counting()
    batches = await drain(built.connector, viewed(built.source, view))
    changes = [c for batch in batches for c in batch.changes]
    assert view.lookups == [  # the repository change's (M05-16), then the threads' (M05-17)
        (f"repo/{REPO}",),
        (f"repo/{REPO}/issue/1", f"repo/{REPO}/pull/2"),
    ]
    assert [c.external_id for c in changes] == [
        f"repo/{REPO}",
        f"repo/{REPO}/issue/1",
        f"repo/{REPO}/pull/2",
    ]
    assert changes[0].change_key == f"repo/{REPO}:{changes[0].source_revision}"
    assert all(c.change_key == f"{c.external_id}:{c.source_revision}" for c in changes[1:])


async def test_previous_is_the_views_key_or_null(tmp_path: Path) -> None:
    heads = await repository(
        tmp_path / f"{REPO}.git", [{b"a.md": b"a\n", b"b.md": b"b\n", b"c.md": b"c\n"}]
    )
    built = rig(tmp_path)
    view = Counting()
    long_key = "gone:" + "g" * 2059
    view.entries = {
        file_id(b"a.md"): KnownItem(file_id(b"a.md"), "a", True, None, long_key),
        file_id(b"b.md"): KnownItem(file_id(b"b.md"), "b", False, None, None),
    }
    batches = await drain(built.connector, viewed(built.source, view))
    found = {c.external_id: c for batch in batches for c in batch.changes}
    for path, previous in ((b"a.md", long_key), (b"b.md", None), (b"c.md", None)):
        change = found[file_id(path)]
        assert change.change_key == expected(base_of(change, heads[0]), previous)


async def test_a_repeated_id_chains_to_the_first(tmp_path: Path) -> None:
    view = Counting()
    source_id = uuid4()
    one = Change("deleted", "repo/1/file/a", "gh1:one")
    two = Change("deleted", "repo/1/file/a", "gh1:two")
    chained = await change_keys.chain_keys(KnownItems(source_id, view), [one, two], [0, 1])
    first = expected("gh1:one", None)
    assert [c.change_key for c in chained] == [first, expected("gh1:two", first)]
    assert view.lookups == [("repo/1/file/a",)]


async def test_first_sync_of_many_files_looks_up_each_batch(tmp_path: Path) -> None:
    files = {f"f{n:04}.md".encode(): f"{n}\n".encode() for n in range(1200)}
    await repository(tmp_path / f"{REPO}.git", [files])
    built = rig(tmp_path)
    view = Counting()
    source = viewed(built.source, view)
    batches: list[ChangeBatch] = []
    checkpoint: Checkpoint | None = None
    while not batches or not batches[-1].complete:
        before = len(view.lookups)
        batch = await built.connector.changes(source, checkpoint)
        ids = tuple(c.external_id for c in batch.changes)  # the repository change's (M05-16) too
        assert view.lookups[before:] == ([ids] if ids else [])
        assert len(ids) <= CHANGES_PER_BATCH
        assert all(c.change_key.startswith("gh2:") for c in batch.changes if is_git(c))
        batches.append(batch)
        checkpoint = batch.next_checkpoint
    assert len([b for b in batches if any(is_git(c) for c in b.changes)]) >= 3
    reported = [c.external_id for b in batches for c in b.changes if "/file/" in c.external_id]
    assert sorted(reported) == sorted(file_id(path) for path in files)


# --- criterion 3 -----------------------------------------------------------------------------


@pytest.mark.parametrize("error", [KnownItemsUnavailable(), RuntimeError("synthetic")])
@pytest.mark.parametrize("per_batch", [1, 500])
async def test_a_raising_view_returns_no_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, per_batch: int
) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n", b"b.md": b"b\n"}])
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", per_batch)
    built = rig(tmp_path)
    source = viewed(built.source, Counting(error))
    with pytest.raises(type(error)):
        await drain(built.connector, source)


async def test_the_default_view_fails_a_batch_with_a_git_change(tmp_path: Path) -> None:
    await repository(tmp_path / f"{REPO}.git", [{b"a.md": b"a\n"}])
    built = rig(tmp_path)
    source = replace(built.source, known=no_known_items(built.source.id))
    with pytest.raises(KnownItemsUnavailable):
        await drain(built.connector, source)


# --- criterion 4 -----------------------------------------------------------------------------


async def test_replay_and_the_next_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / f"{REPO}.git"
    await repository(path, [{b"a.md": b"a\n", b"b.md": b"b\n"}])
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 2)
    built = rig(tmp_path)
    view = Counting()
    source = viewed(built.source, view)
    replayed: list[str] = []

    async def pages() -> list[Change]:
        """One pass, each page read twice over the same view and then applied."""
        found: list[Change] = []
        checkpoint: Checkpoint | None = None
        while True:
            batch = await built.connector.changes(source, checkpoint)
            if checkpoint is not None:  # a first page syncs, so it is replayed below
                again = await built.connector.changes(source, checkpoint)
                assert list(again.changes) == list(batch.changes)
                assert again.next_checkpoint == batch.next_checkpoint
                replayed.append(checkpoint.value)
            view.apply(batch.changes)
            found += batch.changes
            checkpoint = batch.next_checkpoint
            if batch.complete:
                return found

    first_page = await built.connector.changes(source, None)
    replayed_page = await built.connector.changes(source, None)
    assert list(first_page.changes) == list(replayed_page.changes)
    await pages()
    await add_commits(path, [{b"a.md": None}])
    deleted = await pages()
    await add_commits(path, [{b"a.md": b"a\n"}])
    await pages()
    await add_commits(path, [{b"a.md": None}])
    again = await pages()

    def of(changes: list[Change]) -> str:
        (change,) = (c for c in changes if c.external_id == file_id(b"a.md"))
        assert change.kind == "deleted"
        return change.change_key

    assert of(again) != of(deleted)
    listed = [value for value in replayed if value.startswith("v3:git:")]
    assert any(value.endswith(":0") for value in listed)  # the batch after a sync
    assert any(not value.endswith(":0") for value in listed)  # a resumed page
