"""An older text of a file and of an issue is read only by those who could read it (M10-17
criterion 1), and the link of an older text of a file names the repository of now at the commit of
that text (M10-18 criteria 1 and 2): through the real sync and reconcile, over HTTP and MCP.
Synthetic data only."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.thread_policy import external_id
from brain.testing import services
from brain.testing.fake_git import add_commits
from brain.testing.postgres import temporary_database
from tests.api.older_link_support import keep_link, kept_link, told_of_now
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA
from tests.mcp.older_support import extract, readers

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

MEMBER, GUEST = user(7), user(9)  # the guest becomes a collaborator later
CELLAR = b"docs/cellar.md"
WAS, NOW = "medlar", "quince"


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, only=[ALPHA]) as made:
        yield made


async def passes(rig: OrgRig) -> None:
    rig.model.touch()
    await rig.sync()
    await rig.reconcile()
    await extract(rig)


def cellar(word: str) -> bytes:
    return f"The cellar keeps the {word}.\n".encode()


@pytest.mark.parametrize("rewritten", [False, True], ids=["a commit", "a rewritten history"])
async def test_a_file_that_was_cleaned_and_opened(rig: OrgRig, rewritten: bool) -> None:
    remote = rig.remotes.paths[ALPHA]
    await add_commits(remote, [{CELLAR: cellar(WAS)}])
    await passes(rig)
    ext = paths.file_id(ALPHA, CELLAR)
    evidence = (await rig.current_evidence(ext))[1]
    assert MEMBER in evidence
    assert GUEST not in evidence
    older = paths.revision(paths.blob_id(cellar(WAS), 40))
    assert await rig.current_revision(ext) == (older, "fetched")
    if rewritten:  # the commit with the older text is in no branch any more
        rig.remotes.push(ALPHA, rig.remotes.heads[ALPHA])
    await add_commits(remote, [{CELLAR: cellar(NOW)}])
    rig.model.touch()
    await rig.sync()
    rig.model.repos[ALPHA].collaborators.append(9)
    await passes(rig)
    async with readers(rig, [MEMBER], [GUEST]) as seen:
        await seen.only_for_before(ext, older, WAS, NOW)


async def test_an_issue_that_was_cleaned_and_opened(rig: OrgRig) -> None:
    thread = rig.model.repos[ALPHA].threads[1]
    thread.body = f"The cellar keeps the {WAS}."
    await passes(rig)
    ext = external_id("issue", ALPHA, 1)
    assert GUEST not in (await rig.current_evidence(ext))[1]
    older = (await rig.current_revision(ext))[0]
    thread.body = f"The cellar keeps the {NOW}."
    rig.model.touch()
    await rig.sync()
    rig.model.repos[ALPHA].collaborators.append(9)
    await passes(rig)
    async with readers(rig, [MEMBER], [GUEST]) as seen:
        await seen.only_for_before(ext, older, WAS, NOW)


def at_commit(remote: Path, commit: str, path: bytes) -> bytes:
    """What ``commit`` of ``remote`` has at ``path``."""
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(remote)}
    command = ["/usr/bin/git", f"--git-dir={remote}", "show", f"{commit}:{path.decode()}"]
    return subprocess.run(command, env=env, capture_output=True, check=True).stdout


async def test_the_link_after_the_repository_was_renamed(rig: OrgRig) -> None:
    """M10-18: who became a collaborator after the renaming gets the older text and not the name of
    before. The link has the commit of that text, and the repository has the text there."""
    remote, repo = rig.remotes.paths[ALPHA], rig.model.repos[ALPHA]
    (then,) = await add_commits(remote, [{CELLAR: cellar(WAS)}])
    await passes(rig)
    ext = paths.file_id(ALPHA, CELLAR)
    older = (await rig.current_revision(ext))[0]
    former = await kept_link(rig, ext, older)
    repo.name = "synthetic-cellars"
    rig.remotes.urls[f"https://github.com/{repo.owner}/{repo.name}.git"] = remote
    await add_commits(remote, [{b"docs/other.md": b"Another file.\n"}])
    await passes(rig)
    repo.collaborators.append(9)
    await passes(rig)
    assert await rig.current_revision(ext) == (older, "fetched")
    assert GUEST in (await rig.current_evidence(ext))[1]
    await add_commits(remote, [{CELLAR: cellar(NOW)}])
    await passes(rig)
    await keep_link(rig, ext, older, former)
    async with readers(rig, [MEMBER], [GUEST]) as seen:
        await told_of_now(
            seen,
            ext,
            older,
            text=WAS,
            link=f"https://github.com/{repo.owner}/{repo.name}/blob/{then}/docs/cellar.md",
            former=["alpha"],
        )
    assert at_commit(remote, then, CELLAR) == cellar(WAS)
