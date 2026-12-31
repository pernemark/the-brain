"""A served synthetic repository and its mirror for the history name's tests (M12-108)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import trustme

from brain.testing.fake_git import add_commits, make_repository
from tests.core.git_servers import git_server, run_git
from tests.core.git_support import (
    HOST,
    SOURCE,
    RecordingRunner,
    ca_file,
    entry,
    pinned,
    server_tls,
)

HISTORY = "refs/brain/history/"
SYNCED = "refs/brain/synced"


class History:
    """``served/repo.git`` over the local HTTPS stand-in, and the real store through its pin."""

    def __init__(self, tmp_path: Path) -> None:
        self.served = tmp_path / "served"
        self.served.mkdir()
        self.repo = self.served / "repo.git"
        self.root = tmp_path / "mirrors"
        self.root.mkdir()
        self.tmp = tmp_path
        self.runner = RecordingRunner()
        self.url = ""
        self.count = 0

    @contextmanager
    def serving(self, ca: trustme.CA) -> Iterator[History]:
        with git_server(self.served, tls=server_tls(ca)) as server:
            self.url = server.url(HOST, "repo.git")
            self.store = pinned(
                self.root,
                allow=[entry(HOST, server.port)],
                ca_path=ca_file(ca, self.tmp),
                runner=self.runner,
            ).store
            yield self

    async def build(self, count: int = 3) -> list[str]:
        return await make_repository(self.repo, [self._change() for _ in range(count)])

    def _change(self) -> dict[bytes, bytes]:
        self.count += 1
        return {b"f": f"change {self.count}".encode()}

    async def push(self, count: int = 1, branch: str = "main") -> list[str]:
        changes = [self._change() for _ in range(count)]
        return await add_commits(self.repo, changes, branch=branch)

    def git(self, *args: str) -> str:
        return run_git(*args, cwd=self.repo).decode("ascii").strip()

    def point(self, sha: str, branch: str = "main") -> None:
        self.git("update-ref", f"refs/heads/{branch}", sha)

    def merge(self, first: str, second: str, branch: str = "main") -> str:
        who = ("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid")
        sha = self.git(
            *who, "commit-tree", f"{first}^{{tree}}", "-p", first, "-p", second, "-m", "merge"
        )
        self.point(sha, branch)
        return sha

    def is_ancestor(self, older: str, newer: str) -> bool:
        listed = self.git("rev-list", newer).split()
        return older in listed

    async def sync(self, *branches: str) -> str | None:
        self.runner.calls.clear()
        names = branches or ("main",)
        found = await self.store.sync("r1", self.url, branches=names)
        return found[names[0]]

    async def name(self, head: str) -> str | None:
        mirror = await self.store.open("r1")
        assert mirror is not None
        return await mirror.history(head)

    async def synced_name(self, *branches: str) -> str:
        head = await self.sync(*branches)
        assert head is not None
        name = await self.name(head)
        assert name is not None
        return name

    @property
    def mirror(self) -> Path:
        return self.root / str(SOURCE) / "r1.git"

    def older_sync(self, branch: str = "main") -> str | None:
        """What a worker of a release before M12-108 leaves in the mirror after a sync of
        ``branch``: the branch and ``refs/brain/synced`` move in one transaction, and the ref of
        the history's name is not known to it."""
        head = self.git("rev-parse", "--verify", f"refs/heads/{branch}")
        self.mirror_git("fetch", "-q", "--no-write-fetch-head", str(self.repo), head)
        refs = self.refs()
        zero = "0" * 40
        lines = [
            f"update refs/heads/{branch} {head} {refs.get(f'refs/heads/{branch}', zero)}",
            f"update {SYNCED} {head} {refs.get(SYNCED, zero)}",
        ]
        self.mirror_git("update-ref", "--stdin", stdin="".join(f"{a}\n" for a in lines).encode())
        return head

    def mirror_git(self, *args: str, stdin: bytes | None = None) -> str:
        return run_git(*args, cwd=self.mirror, input=stdin).decode("ascii").strip()

    def refs(self) -> dict[str, str]:
        out = self.mirror_git("for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split(" ") for line in out.splitlines())

    def names(self) -> list[str]:
        return [ref.removeprefix(HISTORY) for ref in self.refs() if ref.startswith(HISTORY)]
