"""Reads of a mirror by object id (M05-7 criterion 9), on repositories built by ``make_repository``
and synced through the local transport."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from brain.core import git_object_policy
from brain.core.connector_api import Mirror
from brain.core.connector_errors import MirrorFailed, ResponseTooLarge
from brain.testing.fake_git import (
    BASE_TIME,
    Commit,
    Content,
    Executable,
    Submodule,
    Symlink,
    add_commits,
    local_mirrors,
    make_repository,
)
from tests.core.git_support import SOURCE, RecordingRunner, git, subcommand  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
URL = "https://git.test/org/repo.git"
SUB = "c" * 40
LONG = b"synthetic line\n" * 20


async def _mirror(tmp_path: Path, repo: Path, runner: RecordingRunner | None = None) -> Mirror:
    root = tmp_path / "mirrors"
    root.mkdir(exist_ok=True)
    store = local_mirrors(SOURCE, root, {URL: repo}, runner=runner)
    await store.sync("r1", URL, branches=["main"])
    mirror = await store.open("r1")
    assert mirror is not None
    return mirror


async def test_head_and_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            Commit({b"a": b"1"}, offset="+0530", when=BASE_TIME),
            Commit({b"a": b"2"}, offset="-1200", when=BASE_TIME + 3600, message=b"second\n"),
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    assert await mirror.head("main") == ids[1]
    assert await mirror.head("other") is None
    assert await mirror.has_commit(ids[0])
    assert not await mirror.has_commit("d" * 40)
    first, second = await mirror.commit(ids[0]), await mirror.commit(ids[1])
    assert first.parents == ()
    assert second.parents == (ids[0],)
    assert first.committed_at == datetime.fromtimestamp(BASE_TIME, UTC)
    assert second.committed_at == datetime.fromtimestamp(BASE_TIME + 3600, UTC)
    assert first.committed_at.tzinfo is UTC
    assert second.message == b"second\n"
    assert second.author_name == b"Synthetic Author"
    assert len(second.tree) == 40
    assert b"example.invalid" not in repr(second).encode()


async def test_tree_kinds(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {
                b"file": b"x",
                b"tool": Executable(b"#!/bin/sh\n"),
                b"link": Symlink(b"file"),
                b"sub": Submodule(SUB),
                b"dir/inner": b"y",
            }
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    entries = {entry.path: entry for entry in await mirror.tree(ids[0])}
    assert {path: (e.kind, e.mode) for path, e in entries.items()} == {
        b"file": ("blob", "100644"),
        b"tool": ("blob", "100755"),
        b"link": ("symlink", "120000"),
        b"sub": ("submodule", "160000"),
        b"dir/inner": ("blob", "100644"),
    }
    assert entries[b"file"].size == 1
    assert entries[b"link"].size is None
    assert entries[b"sub"].sha == SUB


async def test_changes_and_force_push(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {b"keep": b"k", b"edit": b"1", b"gone": b"g", b"old-name": LONG, b"kind": b"t"},
            {
                b"edit": b"2",
                b"gone": None,
                b"old-name": None,
                b"new-name": LONG,
                b"added": b"a",
                b"kind": Symlink(b"keep"),
            },
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    changes = await mirror.changes(ids[0], ids[1])
    seen = {(c.status, c.old_path, c.new_path) for c in changes}
    assert seen == {
        ("modified", b"edit", b"edit"),
        ("deleted", b"gone", None),
        ("renamed", b"old-name", b"new-name"),
        ("added", None, b"added"),
        ("type_changed", b"kind", b"kind"),
    }
    added = next(c for c in changes if c.status == "added")
    assert added.old_sha is None
    assert added.new_sha is not None
    # A force push to an unrelated history: the old commit stays readable (no gc runs).
    rewritten = await add_commits(repo, [Commit({b"fresh": b"f"}, orphan=True)])
    root = tmp_path / "mirrors"
    store = local_mirrors(SOURCE, root, {URL: repo})
    assert await store.sync("r1", URL, branches=["main"]) == {"main": rewritten[0]}
    unrelated = await mirror.changes(ids[1], rewritten[0])
    assert {c.status for c in unrelated} == {"deleted", "added"}
    assert await mirror.has_commit(ids[1])
    assert await mirror.head("main") == rewritten[0]


async def test_blob_size_checked_before_reading(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"x" * 100}])
    runner = RecordingRunner()
    mirror = await _mirror(tmp_path, repo, runner)
    (entry,) = await mirror.tree(ids[0])
    runner.calls.clear()
    with pytest.raises(ResponseTooLarge):
        await mirror.blob(entry.sha, max_bytes=99)
    reads = [call for call in runner.calls if subcommand(call) == "cat-file"]
    assert [call.argv[-3:] for call in reads] == [
        ("-t", "--end-of-options", entry.sha),
        ("-s", "--end-of-options", entry.sha),
    ]
    assert await mirror.blob(entry.sha, max_bytes=100) == b"x" * 100
    with pytest.raises(ResponseTooLarge):
        await mirror.read_path(ids[0], b"a", max_bytes=99)


async def test_read_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    names: dict[bytes, Content] = {
        b":/x": b"colon-slash",
        b":/y": b"sibling",
        b"*": b"star",
        b"b": b"star-sibling",
        b":(glob)*": b"glob",
        b":(glob)z": b"glob-sibling",
        b"a[1]": b"bracket",
        b"a1": b"bracket-sibling",
        b"\xff\xfe": b"non-utf-8",
        b"new\nline": b"newline",
        b"dir/file": b"in-dir",
        b"link": Symlink(b"dir/file"),
        b"sub": Submodule(SUB),
        b"tool": Executable(b"run"),
    }
    ids = await make_repository(repo, [names])
    mirror = await _mirror(tmp_path, repo)
    for path in (b":/x", b"*", b":(glob)*", b"a[1]", b"\xff\xfe", b"new\nline", b"dir/file"):
        content = names[path]
        assert await mirror.read_path(ids[0], path, max_bytes=100) == content, path
    assert await mirror.read_path(ids[0], b"tool", max_bytes=100) == b"run"
    for path in (b"missing", b"dir", b"link", b"sub", b"dir/missing", b"a[1]/x"):
        assert await mirror.read_path(ids[0], path, max_bytes=100) is None, path
    paths = {entry.path for entry in await mirror.tree(ids[0])}
    assert b"\xff\xfe" in paths
    assert b"new\nline" in paths


async def test_wrong_object_type(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    mirror = await _mirror(tmp_path, repo)
    commit = await mirror.commit(ids[0])
    (entry,) = await mirror.tree(ids[0])
    for call in (
        lambda: mirror.commit(commit.tree),
        lambda: mirror.tree(commit.tree),
        lambda: mirror.changes(ids[0], entry.sha),
        lambda: mirror.blob(ids[0], max_bytes=10),
        lambda: mirror.read_path(commit.tree, b"a", max_bytes=10),
    ):
        with pytest.raises(MirrorFailed) as info:
            await call()
        assert info.value.reason == "bad_object"
    with pytest.raises(MirrorFailed) as info:
        await mirror.commit("d" * 40)
    assert info.value.reason == "not_found"
    assert not await mirror.has_commit(commit.tree)


async def test_entry_and_change_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(
        repo,
        [
            {b"a": b"1", b"b": b"2", b"c": b"3"},
            {b"a": b"4", b"b": b"5", b"c": b"6"},
        ],
    )
    mirror = await _mirror(tmp_path, repo)
    monkeypatch.setattr(git_object_policy, "MAX_TREE_ENTRIES", 3)
    monkeypatch.setattr(git_object_policy, "MAX_CHANGES", 3)
    assert len(await mirror.tree(ids[0])) == 3
    assert len(await mirror.changes(ids[0], ids[1])) == 3
    monkeypatch.setattr(git_object_policy, "MAX_TREE_ENTRIES", 2)
    monkeypatch.setattr(git_object_policy, "MAX_CHANGES", 2)
    for call in (lambda: mirror.tree(ids[0]), lambda: mirror.changes(ids[0], ids[1])):
        with pytest.raises(MirrorFailed) as info:
            await call()
        assert info.value.reason == "too_many"


def test_path_bound_is_exact() -> None:
    sha = "a" * 40
    at = b"100644 blob " + sha.encode() + b"       1\t" + b"p" * 4096 + b"\x00"
    assert git_object_policy.tree_entries(at)[0].path == b"p" * 4096
    over = b"100644 blob " + sha.encode() + b"       1\t" + b"p" * 4097 + b"\x00"
    with pytest.raises(MirrorFailed) as info:
        git_object_policy.tree_entries(over)
    assert info.value.reason == "too_many"
