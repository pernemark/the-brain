"""M05-4 criterion 2: revisions are object ids (decision 3). Synthetic repositories only."""

from __future__ import annotations

import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.testing.fake_git import add_commits, local_mirrors
from tests.connectors.github.git_support import (
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.sync_support import ok, record, repo_url

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
CONTENTS = {b"empty": b"", b"text.md": b"# synthetic\nline two\n", b"bin.dat": bytes(range(256))}
URL = "https://github.com/synthetic-org/synthetic-repo-1.git"


def _git(cwd: Path, *args: str, stdin: bytes | None = None) -> bytes:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(
        ["/usr/bin/git", *args], cwd=cwd, env=env, input=stdin, capture_output=True, check=True
    )
    return done.stdout


async def test_blob_id_matches_git(tmp_path: Path) -> None:
    # SHA-1, through the store.
    await repository(tmp_path / "r.git", [CONTENTS])
    store = local_mirrors(uuid4(), tmp_path / "m", {URL: tmp_path / "r.git"})
    (tmp_path / "m").mkdir(exist_ok=True)
    heads = await store.sync("r1", URL, branches=["main"])
    mirror = await store.open("r1")
    assert mirror is not None
    assert heads["main"] is not None
    entries = {entry.path: entry.sha for entry in await mirror.tree(heads["main"])}
    for path, content in CONTENTS.items():
        assert paths.blob_id(content, 40) == entries[path]
    # SHA-256: the store makes SHA-1 mirrors, so this compares with git run here.
    work = tmp_path / "sha256"
    work.mkdir()
    _git(work, "init", "--quiet", "--object-format=sha256", ".")
    for path, content in CONTENTS.items():
        (work / path.decode()).write_bytes(content)
        hashed = _git(work, "hash-object", "--", path.decode()).decode().strip()
        assert paths.blob_id(content, 64) == hashed
    _git(work, "add", "--", *(path.decode() for path in CONTENTS))
    identity = ("-c", "user.name=Synthetic Author", "-c", "user.email=author@example.invalid")
    _git(work, *identity, "commit", "--quiet", "-m", "synthetic")
    listed = _git(work, "ls-tree", "-r", "-z", "HEAD").split(b"\x00")
    found = {
        line.split(b"\t", 1)[1]: line.split(b" ")[2].split(b"\t")[0] for line in listed if line
    }
    for path, content in CONTENTS.items():
        assert paths.blob_id(content, 64) == found[path].decode()
        assert len(found[path]) == 64
    with pytest.raises(ValueError, match="40 or 64"):
        paths.blob_id(b"", 41)


async def test_discover_and_fetch_agree(tmp_path: Path) -> None:
    files = {**CONTENTS, b"dir/nested.py": b"print('synthetic')\n", b"run.sh": b"#!/bin/sh\n"}
    await repository(tmp_path / "r.git", [files])
    value = record(1001)
    built = git_run(
        tmp_path,
        [*listing(value), ok(repo_url(1001), value, times=len(files))],
        {git_url(name_of(1001)): tmp_path / "r.git"},
    )
    found = items_of(await built.connector.discover(built.source), 1001)
    listed = {key: item for key, item in found.items() if "/file/" in key}
    assert len(listed) == len(files)
    for item in listed.values():
        fetched = await built.connector.fetch(built.source, item.ref)
        assert fetched.source_revision == item.ref.source_revision
        assert fetched.ref == item.ref
        assert fetched.path == item.ref.path


async def test_unchanged_file_same_revision(tmp_path: Path) -> None:
    await repository(tmp_path / "r.git", [{b"keep.md": b"same\n", b"other.md": b"one\n"}])
    value = record(1001)
    built = git_run(
        tmp_path,
        [*listing(value, times=2)],
        {git_url(name_of(1001)): tmp_path / "r.git"},
    )
    before = items_of(await built.connector.discover(built.source), 1001)
    await add_commits(tmp_path / "r.git", [{b"other.md": b"two\n"}])
    after = items_of(await built.connector.discover(built.source), 1001)
    keep = "repo/1001/file/keep.md"
    other = "repo/1001/file/other.md"
    assert after[keep].ref == before[keep].ref
    assert after[other].ref.source_revision != before[other].ref.source_revision
    assert len([key for key in after if "/commit/" in key]) == 2
