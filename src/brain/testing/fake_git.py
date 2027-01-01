"""The Git mirror store's fake (D7, ``docs/work/M05-7.md`` decision 11). Synthetic data only.

- :func:`make_repository` builds a bare synthetic repository from a list of snapshots (each a
  mapping of path bytes to content, or a :class:`Commit`), with Git plumbing run through
  ``brain.core.git_process`` in the test process: every tree and commit object is written by
  ``hash-object`` from bytes built here, with fixed synthetic author data and dates, so the same
  input gives the same object ids on every run. One ``hash-object`` writes all objects of a kind
  (M12-129): the ids that link them are computed here and compared with the ids Git answers.
  :func:`add_commits` extends a branch.
- :func:`local_mirrors` returns the real :class:`MirrorStore` whose remote transport fetches from
  a mapped local repository instead of the network. Everything else is the real store: URL, key
  and path rules, locks, bounds, the protocol and quarantine checks, reads.

Names: hosts under ``.test``, authors ``Synthetic Author <author@example.invalid>``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from brain.config import Settings
from brain.core import git_process
from brain.core.connector_errors import FetchRefused, MirrorFailed
from brain.core.fetch_client import Fetcher
from brain.core.git_calls import GitResult, RemoteSpec, Runner, Setup
from brain.core.git_mirror import MirrorStore, build_store
from brain.core.git_object_policy import entry_records
from brain.core.git_process import ProcessRunner
from brain.core.git_remote import check_credential
from brain.core.git_url_policy import remote_url

AUTHOR = b"Synthetic Author <author@example.invalid>"
BASE_TIME = 1_700_000_000
GIT = Path("/usr/bin/git")


@dataclass(frozen=True)
class Symlink:
    target: bytes


@dataclass(frozen=True)
class Submodule:
    sha: str


@dataclass(frozen=True)
class Executable:
    content: bytes


Content = bytes | Symlink | Submodule | Executable | None


@dataclass(frozen=True)
class Commit:
    """One synthetic commit: ``changes`` applied to the previous snapshot (None deletes a path),
    or to an empty tree when ``orphan``. ``raw`` replaces the whole commit object (written with
    ``--literally``, for objects ``fsck`` rejects)."""

    changes: Mapping[bytes, Content] = field(default_factory=dict)
    message: bytes = b"synthetic commit\n"
    offset: str = "+0000"
    when: int | None = None
    orphan: bool = False
    raw: bytes | None = None


@contextlib.contextmanager
def _setup(binary: Path) -> Iterator[Setup]:
    with tempfile.TemporaryDirectory(prefix="fake-git-") as name:
        tools = Path(name)
        for part in ("home", "hooks", "tmp"):
            os.mkdir(tools / part, 0o700)
        yield Setup(binary, tools / "home", tools / "hooks", tools / "tmp", 60.0, 1024**3)


async def _git(
    setup: Setup, git_dir: Path | None, *args: str, stdin: bytes | None = None
) -> GitResult:
    call = git_process.local_call(setup, git_dir, args, stdin=stdin, stdout_limit=64 * 1024**2)
    result = await ProcessRunner(4).run(call)
    if result.status != 0:
        raise AssertionError("a fake_git command failed")
    return result


class _Objects:
    """The objects of one call, by kind and id, until :meth:`write` gives them to Git."""

    def __init__(self) -> None:
        self._pending: dict[str, dict[str, bytes]] = {"blob": {}, "tree": {}, "commit": {}}

    def add(self, kind: str, data: bytes) -> str:
        sha = hashlib.sha1(b"%s %d\x00%s" % (kind.encode(), len(data), data)).hexdigest()
        self._pending[kind][sha] = data
        return sha

    async def write(self, setup: Setup, repo: Path) -> None:
        """One ``hash-object`` for each kind; Git must answer the ids that :meth:`add` gave."""
        for kind, objects in self._pending.items():
            if not objects:
                continue
            with tempfile.TemporaryDirectory(dir=setup.tmp) as name:
                for sha, data in objects.items():
                    (Path(name) / sha).write_bytes(data)
                paths = "".join(f"{name}/{sha}\n" for sha in objects)
                args = ("hash-object", "-t", kind, "-w", "--no-filters", "--stdin-paths")
                result = await _git(setup, repo, *args, stdin=os.fsencode(paths))
            if result.stdout.decode("ascii").split() != list(objects):
                raise AssertionError("fake_git computed an id that Git does not")


async def _write_literally(setup: Setup, repo: Path, data: bytes) -> str:
    args = ("hash-object", "-t", "commit", "-w", "--literally", "--stdin")
    result = await _git(setup, repo, *args, stdin=data)
    return result.stdout.decode("ascii").strip()


Entry = tuple[str, str]  # (mode, sha)


def _tree(objects: _Objects, files: Mapping[bytes, Entry]) -> str:
    """The tree of ``files`` (nested paths): its id, and its objects in ``objects``."""
    here: dict[bytes, Entry] = {}
    below: dict[bytes, dict[bytes, Entry]] = {}
    for path, entry in files.items():
        head, slash, rest = path.partition(b"/")
        if slash:
            below.setdefault(head, {})[rest] = entry
        else:
            here[head] = entry
    for name, inner in below.items():
        here[name] = ("40000", _tree(objects, inner))

    def order(name: bytes) -> bytes:
        return name + b"/" if here[name][0] == "40000" else name

    data = b"".join(
        here[name][0].encode() + b" " + name + b"\x00" + bytes.fromhex(here[name][1])
        for name in sorted(here, key=order)
    )
    return objects.add("tree", data)


def _entry(objects: _Objects, content: Content) -> Entry | None:
    if content is None:
        return None
    if isinstance(content, Symlink):
        return "120000", objects.add("blob", content.target)
    if isinstance(content, Submodule):
        return "160000", content.sha
    if isinstance(content, Executable):
        return "100755", objects.add("blob", content.content)
    return "100644", objects.add("blob", content)


async def _snapshot(setup: Setup, repo: Path, branch: str) -> tuple[str | None, dict[bytes, Entry]]:
    listed = await _git(
        setup, repo, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}"
    )
    tip = listed.stdout.decode("ascii").strip() or None
    if tip is None:
        return None, {}
    output = (await _git(setup, repo, "ls-tree", "-r", "-z", "-l", "--full-tree", tip)).stdout
    files = {path: (mode.decode(), sha) for mode, _kind, sha, _size, path in entry_records(output)}
    return tip, files


async def add_commits(
    path: Path,
    commits: Sequence[Mapping[bytes, Content] | Commit],
    *,
    branch: str = "main",
    binary: Path = GIT,
) -> list[str]:
    """Commit ``commits`` on ``branch`` of the bare repository ``path``; their ids in order."""
    with _setup(binary) as setup:
        return await _commit_all(setup, path, commits, branch)


async def _commit_all(
    setup: Setup, path: Path, commits: Sequence[Mapping[bytes, Content] | Commit], branch: str
) -> list[str]:
    tip, files = await _snapshot(setup, path, branch)
    made: list[str] = []
    objects = _Objects()
    for index, item in enumerate(commits):
        spec = item if isinstance(item, Commit) else Commit(changes=dict(item))
        if spec.orphan:
            tip, files = None, {}
        for name, content in spec.changes.items():
            entry = _entry(objects, content)
            if entry is None:
                files.pop(name, None)
            else:
                files[name] = entry
        if spec.raw is not None:
            sha = await _write_literally(setup, path, spec.raw)
        else:
            tree = _tree(objects, files)
            when = spec.when if spec.when is not None else BASE_TIME + 60 * index
            stamp = f"{when} {spec.offset}".encode()
            lines = [b"tree " + tree.encode()]
            if tip is not None:
                lines.append(b"parent " + tip.encode())
            lines.append(b"author " + AUTHOR + b" " + stamp)
            lines.append(b"committer " + AUTHOR + b" " + stamp)
            sha = objects.add("commit", b"\n".join(lines) + b"\n\n" + spec.message)
        tip = sha
        made.append(sha)
    await objects.write(setup, path)
    if made:
        await _git(setup, path, "update-ref", f"refs/heads/{branch}", made[-1])
    return made


async def make_repository(
    path: Path,
    commits: Sequence[Mapping[bytes, Content] | Commit],
    *,
    branch: str = "main",
    binary: Path = GIT,
) -> list[str]:
    """A new bare repository at ``path`` with ``commits`` on ``branch``; their ids in order."""
    with _setup(binary) as setup:
        await _git(setup, None, "init", "--quiet", "--bare", "--template=", str(path))
        await _git(setup, path, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        return await _commit_all(setup, path, commits, branch)


class LocalRemote:
    """The fake transport: a mapped URL fetches from a local repository; nothing else does."""

    def __init__(self, remotes: Mapping[str, Path]) -> None:
        self._remotes = {remote_url(url).text: Path(path) for url, path in remotes.items()}

    def __repr__(self) -> str:
        return "<LocalRemote>"

    @property
    def fetcher(self) -> Fetcher | None:
        return None

    async def prepare(self, url: object, credential: object) -> RemoteSpec:
        parsed = remote_url(url)
        if parsed.scheme != "https":
            raise FetchRefused("scheme")
        check_credential(credential, parsed, plain_http=False)
        path = self._remotes.get(parsed.text)
        if path is None:
            raise FetchRefused("url")
        if not path.is_dir():
            raise MirrorFailed("not_found")
        return git_process.local_remote(path)


def local_mirrors(
    source_id: UUID,
    tmp_dir: Path,
    remotes: Mapping[str, Path],
    *,
    runner: Runner | None = None,
    **settings: Any,
) -> MirrorStore:
    """The real store of ``source_id`` rooted at ``tmp_dir``, fetching ``remotes`` locally."""
    configured = Settings.model_validate({"git_mirror_dir": str(tmp_dir), **settings})
    return build_store(configured, source_id, LocalRemote(remotes), runner)
