"""A history of the synthetic organisation that is rewritten (``docs/work/M05-26.md``), and every
answer a person gets of a file: ``read``, ``search`` and ``related``, over HTTP and in both MCP
modes. ``search`` runs over scripted engines, the rest over the catalog of the rig. Synthetic
data only.
"""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from brain.api.app import create_app
from brain.config import Settings
from brain.connectors.github import git_path_policy as paths
from brain.relationships import link_job
from brain.testing.fake_git import Commit, Content, add_commits
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.read_support import WIDE_LIMITS
from tests.api.run_support import CountingAuthenticator, connections_to
from tests.api.search_support import SearchWorld, search_world
from tests.connectors.github.kit_scenario import user
from tests.connectors.github.org_engine_support import OrgRig
from tests.connectors.github.org_fake import ALPHA
from tests.connectors.github.org_git import point
from tests.extraction.job_support import job
from tests.mcp.older_support import extract
from tests.mcp.support import MODES, Mcp, mcp_over
from tests.search import query_support as q

MEMBER, GUEST = user(7), user(9)  # the guest becomes a collaborator later
JOINED, NEW = "joined", "new"  # mapped to a principal named already, and to the guest
CELLAR, SECRET, README = b"docs/cellar.md", b"docs/secret.md", b"README.md"
TEXT = b"The cellar keeps the medlar.\n"
INDEX = b"# Synthetic alpha\n\n[cellar](docs/cellar.md)\n"
HIDDEN = b"The synthetic vault code.\n"
MESSAGE = b"add the synthetic vault code\n"


def file_id(path: bytes) -> str:
    return paths.file_id(ALPHA, path)


def git_in(remote: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(remote)}
    command = ["/usr/bin/git", f"--git-dir={remote}", *args]
    return subprocess.run(command, env=env, capture_output=True, check=False)


def at_commit(remote: Path, commit: str, path: bytes) -> bytes | None:
    found = git_in(remote, "show", f"{commit}:{path.decode()}")
    return found.stdout if found.returncode == 0 else None


def reaches(remote: Path, commit: str, head: str) -> bool:
    return git_in(remote, "merge-base", "--is-ancestor", commit, head).returncode == 0


async def push(rig: OrgRig, files: dict[bytes, Content], message: bytes = b"push\n") -> str:
    (head,) = await add_commits(rig.remotes.paths[ALPHA], [Commit(files, message=message)])
    return head


async def rewrite(
    rig: OrgRig, files: dict[bytes, Content], *, unrelated: bool = False, branch: str = "main"
) -> str:
    """A head on the first commit, or on nothing, that has ``files``; the former commits are in
    no history of the branch."""
    remote = rig.remotes.paths[ALPHA]
    if branch == "main":
        point(remote, rig.remotes.heads[ALPHA])
    else:
        git_in(remote, "update-ref", f"refs/heads/{branch}", rig.remotes.heads[ALPHA])
    spec = Commit(files, message=b"cleaned\n", orphan=unrelated)
    (head,) = await add_commits(remote, [spec], branch=branch)
    return head


async def passes(rig: OrgRig) -> None:
    rig.model.touch()
    await rig.sync()
    await rig.reconcile()
    await derived(rig)


async def derived(rig: OrgRig) -> None:
    await extract(rig)
    await link_job.build_handler(rig.env)(job(rig.source_id))


@dataclass
class Answers:
    rig: OrgRig
    mcp: Mcp
    engines: SearchWorld

    async def _both(self, who: str, tool: str, path: str, args: dict[str, str]) -> list[bytes]:
        bearer = self.mcp.bearer(who)
        direct = await self.mcp.direct(path, bearer, **args)
        sent = dict(args)
        if tool != "search":
            sent["asset"] = path.rsplit("/", 1)[-1]
        found = [direct.content]
        for mode in MODES:
            told = await self.mcp.call(tool, sent, bearer, mode=mode)
            found.append(told.text.encode())
        return found

    async def asset(self, ext: str) -> UUID:
        return UUID(str((await self.rig.asset(ext))[0]))

    async def read(self, who: str, ext: str, revision: str | None = None) -> list[bytes]:
        named = {} if revision is None else {"revision": revision}
        return await self._both(who, "read", f"/read/{await self.asset(ext)}", named)

    async def every(self, who: str, ext: str) -> list[bytes]:
        """Every answer about the item: read, by its revision's name too, search and related."""
        asset = await self.asset(ext)
        (row,) = await self.rig.rows(
            "SELECT r.id, r.source_revision FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.id = %s",
            asset,
        )
        revision, named = row
        self.engines.node.revisions[asset] = revision
        self.engines.node.keyword = q.found([q.candidate(asset, revision)])
        found = await self.read(who, ext) + await self.read(who, ext, str(named))
        found += await self._both(who, "search", "/search", {"query": "medlar"})
        found += await self._both(who, "related", f"/related/{asset}", {})
        return found


@asynccontextmanager
async def answers(rig: OrgRig, joined: Collection[str] = (MEMBER,)) -> AsyncIterator[Answers]:
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake)
    mapping = FakeMappingProvider(direct={JOINED: list(joined), NEW: [GUEST]})
    async with search_world(database=rig.url) as engines:
        app = create_app(
            Settings(**WIDE_LIMITS),
            {},
            authenticator=counting,
            mapping_provider=mapping,
            connections=connections_to(rig.url),
            store=rig.store,
            engines=engines.engines,
        )
        async with mcp_over(app, fake, counting) as mcp:
            yield Answers(rig, mcp, engines)


def none_names(found: list[bytes], gone: Collection[str]) -> None:
    for body in found:
        for commit in gone:
            assert commit.encode() not in body, "an answer names a commit that is gone"


def one_result(body: bytes) -> Any:
    import json

    (result,) = json.loads(body)["results"]
    return result
