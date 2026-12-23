"""M05-4 criterion 3: which tree entries and commits are items (decisions 4 and 5), and M05-10
criterion 3: the commit window read with one ``Mirror.log`` (decision 3) and the raw-mode
outcome under M05-9's version rule (decision 4).

A synthetic repository with a regular file, an executable, a raw ``100664`` entry (a tree written
with ``hash-object -t tree --literally`` here), a symlink, a submodule entry and a ``.gitmodules``
that names ``https://other.test/x.git`` (never reached).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import COMMIT_WINDOW, tree_listing
from brain.connectors.github import git_path_policy as paths
from brain.core import git_reads
from brain.core.connector_api import CommitInfo, Mirror, MirrorFailed
from brain.testing.fake_git import AUTHOR, Commit, Executable, Submodule, Symlink, add_commits
from tests.connectors.github.git_support import (
    drain,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.sync_support import ok, record, repo_url
from tests.core.git_support import git_version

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


def _raw_mode_expected() -> set[str]:
    # M05-9's version rule (tests/core/test_git_reads.py): git 2.43 lists the raw entry; another
    # version may instead refuse it at sync (fsck), which fails closed.
    return {"available"} if (git_version() or ())[:2] == (2, 43) else {"available", "refused"}


async def test_mode_100664_available(tmp_path: Path) -> None:
    _head, blob = await kinds_repository(tmp_path / "r.git")
    built = rig(tmp_path, checks=1)
    found = items_of(await built.connector.discover(built.source), 1001)
    item = found.get("repo/1001/file/shared.txt")
    if item is None:
        outcome = "refused"
        assert list(found) == ["repo/1001/tree"]  # no file item of the repository
        assert (found["repo/1001/tree"].status, found["repo/1001/tree"].reason) == (
            "skipped",
            "integrity",
        )
        assert await built.mirror(1001) is None  # the removal guard
    else:
        outcome = "available"
        assert item.status == "available"
        assert item.ref.source_revision == f"git:{blob}"
        try:
            fetched = await built.connector.fetch(built.source, item.ref)
        except Exception as error:
            pytest.fail(f"shared.txt is listed but its fetch failed: {type(error).__name__}")
        assert fetched.source_revision == f"git:{blob}"
        assert fetched.content == b"group writable\n"
    version = ".".join(map(str, git_version() or ()))
    print(f"raw mode 100664: {outcome} on git {version}")
    assert outcome in _raw_mode_expected(), f"raw mode 100664: {outcome} on git {version}"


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


def _log_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Every ``log`` (with its ``limit``) and ``commit`` call on any mirror, in order."""
    calls: list[tuple[str, Any]] = []
    log, commit = Mirror.log, Mirror.commit

    async def logged(self: Mirror, head_sha: str, *, limit: int) -> tuple[CommitInfo, ...]:
        calls.append(("log", limit))
        return await log(self, head_sha, limit=limit)

    async def committed(self: Mirror, sha: str) -> CommitInfo:
        calls.append(("commit", sha))
        return await commit(self, sha)

    monkeypatch.setattr(Mirror, "log", logged)
    monkeypatch.setattr(Mirror, "commit", committed)
    return calls


def _numbered(count: int, start: int = 0, message: bytes = b"synthetic commit\n") -> list[Any]:
    return [Commit({b"n": f"{n}\n".encode()}, message=message) for n in range(start, start + count)]


async def test_window_uses_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "r.git"
    await repository(path, _numbered(60))
    calls = _log_spy(monkeypatch)
    built = rig(tmp_path, times=5)  # discover, then two passes of two batches each (M05-11)
    found = items_of(await built.connector.discover(built.source), 1001)
    assert len([key for key in found if "/commit/" in key]) == 60
    assert calls == [("log", COMMIT_WINDOW)]
    await drain(built.connector, built.source)  # the first pass
    new = await add_commits(path, _numbered(3, 60))
    calls.clear()
    changes = [c for batch in await drain(built.connector, built.source) for c in batch.changes]
    commits = [c.external_id for c in changes if "/commit/" in c.external_id]
    assert commits == [f"repo/1001/commit/{sha}" for sha in new]
    assert calls == [("log", COMMIT_WINDOW)]


async def _walk(mirror: Mirror, new: str, stop: str | None) -> list[CommitInfo]:
    """M05-4's walk: one ``commit`` per first parent, at most the window, ending before stop."""
    found: list[CommitInfo] = []
    sha: str | None = new
    while sha is not None and sha != stop and len(found) < COMMIT_WINDOW:
        info = await mirror.commit(sha)
        found.append(info)
        sha = info.parents[0] if info.parents else None
    return found


async def test_window_stop(tmp_path: Path) -> None:
    path = tmp_path / "r.git"
    chain = await repository(path, _numbered(120))
    built = rig(tmp_path, times=2)
    await built.connector.discover(built.source)
    mirror = await built.mirror(1001)
    assert mirror is not None
    head = chain[-1]
    for stop in (chain[-4], chain[0], None):
        window = await tree_listing.window(mirror, head, stop)
        assert window == await _walk(mirror, head, stop)
    assert [info.sha for info in await tree_listing.window(mirror, head, chain[-4])] == [
        chain[-1],
        chain[-2],
        chain[-3],
    ]
    # a force push related through an older ancestor: old is not on the new chain
    subprocess.run(
        ["/usr/bin/git", f"--git-dir={path}", "update-ref", "refs/heads/main", chain[49]],
        env={"PATH": "/usr/bin:/bin", "HOME": str(path), "GIT_CONFIG_NOSYSTEM": "1"},
        check=True,
    )
    rewritten = await add_commits(path, _numbered(60, 500))
    await built.connector.discover(built.source)
    mirror = await built.mirror(1001)
    assert mirror is not None
    window = await tree_listing.window(mirror, rewritten[-1], head)
    assert len(window) == COMMIT_WINDOW
    assert window == await _walk(mirror, rewritten[-1], head)
    assert [info.sha for info in window] == [*reversed(rewritten), *reversed(chain[10:50])]


async def test_window_too_many_is_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "r.git"
    long = b"synthetic commit\n\n" + b"synthetic body line\n" * 40
    await repository(path, _numbered(10, message=long))
    built = rig(tmp_path, times=6)  # two passes of two batches each (M05-11), two discovers
    await drain(built.connector, built.source)
    await add_commits(path, _numbered(10, 10, message=long))
    monkeypatch.setattr(git_reads, "LISTING_BYTES", 8192)  # the tree fits, the commits do not
    failed: list[str] = []
    log = Mirror.log

    async def logged(self: Mirror, head_sha: str, *, limit: int) -> tuple[CommitInfo, ...]:
        try:
            return await log(self, head_sha, limit=limit)
        except MirrorFailed as error:
            failed.append(error.reason)
            raise

    monkeypatch.setattr(Mirror, "log", logged)
    changes = [c for batch in await drain(built.connector, built.source) for c in batch.changes]
    assert [c.external_id for c in changes] == ["repo/1001"]  # an empty Git list
    assert failed == ["too_many"]
    found = items_of(await built.connector.discover(built.source), 1001)
    assert {key: item.reason for key, item in found.items()} == {"repo/1001/tree": "too_many"}
    assert failed == ["too_many", "too_many"]

    async def broken(self: Mirror, head_sha: str, *, limit: int) -> tuple[CommitInfo, ...]:
        raise MirrorFailed("bad_object")

    monkeypatch.setattr(Mirror, "log", broken)  # any other reason from log raises
    with pytest.raises(MirrorFailed) as raised:
        await built.connector.discover(built.source)
    assert raised.value.reason == "bad_object"
