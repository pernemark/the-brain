"""M05-4 criterion 3: which tree entries and commits are items (decisions 4 and 5).

A synthetic repository with a regular file, an executable, a raw ``100664`` entry (a tree written
with ``hash-object -t tree --literally`` here), a symlink, a submodule entry and a ``.gitmodules``
that names ``https://other.test/x.git`` (never reached).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import COMMIT_WINDOW
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import Mirror
from brain.testing.fake_git import AUTHOR, Commit, Executable, Submodule, Symlink, add_commits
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
SUBMODULE = "c" * 40
GITMODULES = b'[submodule "sub"]\n\tpath = sub\n\turl = https://other.test/x.git\n'


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"}
    command = ["/usr/bin/git", f"--git-dir={repo}", *args]
    return subprocess.run(command, env=env, input=stdin, capture_output=True, check=True).stdout


async def kinds_repository(path: Path) -> tuple[str, str]:
    """The repository described above; its head and the ``100664`` entry's blob id."""
    await repository(
        path,
        [
            {
                b".gitmodules": GITMODULES,
                b"README.md": b"# synthetic\n",
                b"link": Symlink(b"../../outside/secret"),
                b"run.sh": Executable(b"#!/bin/sh\necho synthetic\n"),
                b"sub": Submodule(SUBMODULE),
            }
        ],
    )
    head = _git(path, "rev-parse", "main").decode().strip()
    blob = _git(path, "hash-object", "-w", "--stdin", stdin=b"group writable\n").decode().strip()
    top = _git(path, "cat-file", "tree", f"{head}^{{tree}}")
    raw = b"100664 shared.txt\x00" + bytes.fromhex(blob)
    entries = [*_split(top), (b"shared.txt", raw)]
    tree_bytes = b"".join(entry for _, entry in sorted(entries))
    tree = _git(path, "hash-object", "-t", "tree", "-w", "--literally", "--stdin", stdin=tree_bytes)
    message = (
        b"tree " + tree.strip() + b"\nparent " + head.encode() + b"\n"
        b"author " + AUTHOR + b" 1700000600 +0000\n"
        b"committer " + AUTHOR + b" 1700000600 +0000\n\nadd a 100664 entry\n"
    )
    await add_commits(path, [Commit(raw=message)])
    return _git(path, "rev-parse", "main").decode().strip(), blob


def _split(tree: bytes) -> list[tuple[bytes, bytes]]:
    """A raw tree object's entries as ``(name, raw entry)``."""
    found: list[tuple[bytes, bytes]] = []
    while tree:
        end = tree.index(b"\x00")
        name = tree[:end].split(b" ", 1)[1]
        found.append((name, tree[: end + 21]))
        tree = tree[end + 21 :]
    return found


def rig(tmp_path: Path, times: int = 1, checks: int = 0) -> Any:
    value = record(1001)
    exchanges = [*listing(value, times=times)]
    if checks:
        exchanges.append(ok(repo_url(1001), value, times=checks))
    return git_run(tmp_path, exchanges, {git_url(name_of(1001)): tmp_path / "r.git"})


async def test_kinds(tmp_path: Path) -> None:
    await kinds_repository(tmp_path / "r.git")
    built = rig(tmp_path)
    found = items_of(await built.connector.discover(built.source), 1001)
    files = {key: item for key, item in found.items() if "/file" in key}
    assert {key: (item.status, item.reason) for key, item in files.items()} == {
        "repo/1001/file/.gitmodules": ("available", None),
        "repo/1001/file/README.md": ("available", None),
        "repo/1001/file/link": ("skipped", "symlink"),
        "repo/1001/file/run.sh": ("available", None),
        "repo/1001/file/shared.txt": ("available", None),
        "repo/1001/file/sub": ("skipped", "submodule"),
    }
    assert files["repo/1001/file/sub"].ref.source_revision == f"git:{SUBMODULE}"
    for item in files.values():
        assert paths.revision_sha(item.ref.source_revision) is not None
    built.transport.assert_all_used()


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    calls: list[tuple[str, Any]] = []
    for name in ("blob", "read_path"):
        original = getattr(Mirror, name)

        def make(name: str, original: Any) -> Any:
            async def spy(self: Mirror, first: Any, *args: Any, **kwargs: Any) -> Any:
                calls.append((name, first if name == "blob" else args[0]))
                return await original(self, first, *args, **kwargs)

            return spy

        monkeypatch.setattr(Mirror, name, make(name, original))
    return calls


async def test_symlink_target_never_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await kinds_repository(tmp_path / "r.git")
    calls = _spy(monkeypatch)
    built = rig(tmp_path, times=2)
    found = items_of(await built.connector.discover(built.source), 1001)
    await built.connector.changes(built.source, None)
    link_sha = paths.revision_sha(found["repo/1001/file/link"].ref.source_revision)
    assert link_sha is not None
    assert calls == []  # no blob or read_path at all, so never the symlink's
    assert all("other.test" not in url for url in built.urls())


async def test_submodule_not_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await kinds_repository(tmp_path / "r.git")
    calls = _spy(monkeypatch)
    built = rig(tmp_path, checks=1)
    found = items_of(await built.connector.discover(built.source), 1001)
    fetched = await built.connector.fetch(built.source, found["repo/1001/file/.gitmodules"].ref)
    assert fetched.content == GITMODULES  # returned as data, the URL not followed
    assert calls == [("read_path", b".gitmodules")]
    assert all("other.test" not in url for url in built.urls())


async def test_mode_100664_available(tmp_path: Path) -> None:
    _head, blob = await kinds_repository(tmp_path / "r.git")
    built = rig(tmp_path, checks=1)
    found = items_of(await built.connector.discover(built.source), 1001)
    item = found["repo/1001/file/shared.txt"]
    assert item.status == "available"
    assert item.ref.source_revision == f"git:{blob}"
    fetched = await built.connector.fetch(built.source, item.ref)
    assert fetched.source_revision == f"git:{blob}"
    assert fetched.content == b"group writable\n"


async def test_commit_window(tmp_path: Path) -> None:
    path = tmp_path / "r.git"
    first = await repository(path, [{b"n": str(n).encode()} for n in range(100)])
    (side,) = await add_commits(path, [{b"side": b"synthetic side\n"}], branch="side")
    tree = _git(path, "rev-parse", f"{first[-1]}^{{tree}}").decode().strip()
    merge = (
        f"tree {tree}\nparent {first[-1]}\nparent {side}\n".encode()
        + b"author " + AUTHOR + b" 1700100000 +0000\n"
        + b"committer " + AUTHOR + b" 1700100000 +0000\n\nmerge side\n"
    )  # fmt: skip
    (merged,) = await add_commits(path, [Commit(raw=merge)])
    later = await add_commits(path, [{b"n": f"later {n}".encode()} for n in range(49)])
    built = rig(tmp_path)
    found = items_of(await built.connector.discover(built.source), 1001)
    commits = {key.rsplit("/", 1)[1] for key in found if "/commit/" in key}
    chain = [*first, merged, *later]
    assert len(chain) == 150
    assert commits == set(chain[-COMMIT_WINDOW:])
    assert side not in commits
    assert COMMIT_WINDOW == 100
