"""The Git side of the synthetic organisation (``org_fake``): one bare repository per GitHub
repository, built with ``brain.testing.fake_git`` (author ``Synthetic Author``, fixed dates).

Every commit of ``alpha`` is made up front; a step only moves ``main``. A repository of given files
is built once in a process and each case gets a copy of its own (M12-129). Synthetic data only.
"""

from __future__ import annotations

import atexit
import hashlib
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from brain.testing.fake_git import Content, add_commits, make_repository
from tests.connectors.github.org_fake import GitHubModel

LIMIT = 200_000  # ``max_item_bytes`` of the kit's source
NOTES = b"docs/caf\xc3\xa9 notes.md"  # escaped in its id (M05-4 decision 2)
LONG = b"/".join([b"d" * 250] * 9) + b"/long.txt"  # over the id bound: ``file-sha256``
GONE = b"gone.md"
LONG_DIGEST = hashlib.sha256(LONG).hexdigest()
FIRST: dict[bytes, Content] = {
    b"README.md": b"# Synthetic alpha\n",
    b"data.bin": b"\x00\x01synthetic\xff",
    NOTES: b"Synthetic notes\n",
    LONG: b"synthetic long path\n",
    b"move.md": b"Synthetic moved file\n",
    GONE: b"Synthetic file that goes\n",
}
EDITED: dict[bytes, Content] = {
    b"README.md": b"# Synthetic alpha, edited\n",
    b"added.md": b"Synthetic added\n",
    b"move.md": None,
    b"moved.md": b"Synthetic moved file\n",
    GONE: None,
}


def point(remote: Path, head: str) -> None:
    """Push (or force-push) ``main`` of ``remote`` to ``head``."""
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(remote)}
    command = ["/usr/bin/git", f"--git-dir={remote}", "update-ref", "refs/heads/main", head]
    subprocess.run(command, env=env, capture_output=True, check=True)


@dataclass
class Remotes:
    """The bare repositories by URL, each repository's first head, and ``alpha``'s heads:
    ``first``, ``edit`` (deletes ``gone.md``), ``big`` (adds a file over the limit), ``again``
    (adds ``gone.md`` back), ``final`` (on ``edit``) and ``final_big`` (on ``big``)."""

    urls: dict[str, Path]
    paths: dict[int, Path]
    heads: dict[int, str]
    alpha: dict[str, str]

    def push(self, repository_id: int, head: str) -> None:
        point(self.paths[repository_id], head)


# What is built once in a process: (is it ``alpha``, its first files) -> the repository that only
# :func:`_copy` reads, and the commits of :func:`_repository`.
_built: dict[tuple[bool, tuple[tuple[bytes, Content], ...]], tuple[Path, dict[str, str]]] = {}


async def _repository(path: Path, files: dict[bytes, Content], alpha: bool) -> dict[str, str]:
    """A repository of ``files`` at ``path``, with ``alpha``'s later commits; their ids by name."""
    (first,) = await make_repository(path, [files])
    if not alpha:
        return {"first": first}
    (edit,) = await add_commits(path, [EDITED])
    (big,) = await add_commits(path, [{b"big.bin": b"x" * (LIMIT + 1)}])
    (again,) = await add_commits(path, [{GONE: FIRST[GONE]}])
    point(path, edit)
    (final,) = await add_commits(path, [{b"added.md": None}])
    point(path, big)
    (final_big,) = await add_commits(path, [{b"added.md": None}])
    point(path, first)
    return {
        "first": first,
        "edit": edit,
        "big": big,
        "again": again,
        "final": final,
        "final_big": final_big,
    }


async def _copy(path: Path, files: dict[bytes, Content], alpha: bool) -> dict[str, str]:
    """:func:`_repository` at ``path``, as a copy of the one this process built."""
    key = (alpha, tuple(files.items()))
    if key not in _built:
        root = Path(tempfile.mkdtemp(prefix="org-git-"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        _built[key] = (root / "repo.git", await _repository(root / "repo.git", files, alpha))
    template, commits = _built[key]
    shutil.copytree(template, path, symlinks=True)
    return dict(commits)


async def build(
    model: GitHubModel, root: Path, given: Mapping[str, dict[bytes, Content]] | None = None
) -> Remotes:
    """``given``: the files of a repository's first commit, by repository name."""
    urls: dict[str, Path] = {}
    paths: dict[int, Path] = {}
    heads: dict[int, str] = {}
    alpha: dict[str, str] = {}
    for repo in model.repos.values():
        path = root / f"{repo.id}.git"
        files: dict[bytes, Content] = {b"README.md": f"# Synthetic {repo.name}\n".encode()}
        if repo.name == "alpha":
            files = FIRST
        files = (given or {}).get(repo.name, files)
        commits = await _copy(path, files, repo.name == "alpha")
        urls[f"https://github.com/{repo.owner}/{repo.name}.git"] = path
        paths[repo.id] = path
        heads[repo.id] = commits["first"]
        if repo.name == "alpha":
            alpha = commits
    model.git = paths
    return Remotes(urls, paths, heads, alpha)
