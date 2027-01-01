"""After the history of a branch was rewritten a citation names a commit that the branch still has,
and what is gone is deleted by the reconcile that the next sync asks for (``docs/work/M05-26.md``
criteria 1 to 4). The synthetic organisation with real Git repositories, the real sync and
reconcile on PostgreSQL, over HTTP and MCP. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import change_keys, changes_pass
from brain.connectors.github import git_path_policy as paths
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, ORG2
from tests.connectors.github.rewrite_support import (
    CELLAR,
    HIDDEN,
    INDEX,
    JOINED,
    MESSAGE,
    NEW,
    README,
    SECRET,
    TEXT,
    Answers,
    answers,
    at_commit,
    derived,
    file_id,
    git_in,
    none_names,
    one_result,
    passes,
    push,
    reaches,
    rewrite,
)
from tests.core.history_support import asked

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

WAS, NOW, LATER = b"keeps the medlar.\n", b"keeps the quince.\n", b"keeps the sloe.\n"
KEPT = {README: INDEX, CELLAR: TEXT}
CHANGES = ["rewritten", "unrelated", "renamed", "transferred", "switched"]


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


async def changed(rig: OrgRig, change: str, files: dict[bytes, Any]) -> str:
    """Rewrite the history of the branch in the way of ``change``; the new head."""
    repo, remote = rig.model.repos[ALPHA], rig.remotes.paths[ALPHA]
    branch = "main"
    if change == "switched":
        branch = repo.default_branch = "next"
    head = await rewrite(rig, files, unrelated=change == "unrelated", branch=branch)
    if change == "renamed":
        repo.name = "synthetic-cellars"
    if change == "transferred":
        repo.owner, repo.teams = ORG2, []  # a team is of its organisation
    rig.remotes.urls[f"https://github.com/{repo.owner}/{repo.name}.git"] = remote
    return head


def link(rig: OrgRig, commit: str, path: bytes = CELLAR) -> str:
    repo = rig.model.repos[ALPHA]
    return f"https://github.com/{repo.owner}/{repo.name}/blob/{commit}/{paths.escape(path)}"


async def cited(
    seen: Answers, who: str, path: bytes, revision: str | None = None
) -> dict[str, Any]:
    body = (await seen.read(who, file_id(path), revision))[0]
    assert json.loads(body)["status"] == "ok", body
    return dict(one_result(body))


# --- criteria 1 and 4: a file that stays as it was, and a person who gets the repository later ----


@pytest.mark.parametrize("first", ["sync", "reconcile"])
@pytest.mark.parametrize("change", CHANGES)
async def test_no_answer_names_a_commit_that_is_gone(rig: OrgRig, change: str, first: str) -> None:
    """Red on: the link at the former head; the link only where the file changed; the history not
    told by the sync or the listing."""
    remote = rig.remotes.paths[ALPHA]
    then = await push(rig, {README: INDEX, CELLAR: TEXT, SECRET: HIDDEN}, MESSAGE)
    await passes(rig)
    async with answers(rig) as seen:
        assert link(rig, then).encode() in (await seen.read(JOINED, file_id(CELLAR)))[0]
        head = await changed(rig, change, KEPT)
        rig.model.repos[ALPHA].collaborators.append(9)
        runs = [rig.sync, rig.reconcile] if first == "sync" else [rig.reconcile, rig.sync]
        for run in runs * 3:
            rig.model.touch()
            await run()
            await derived(rig)
            found = await seen.every(NEW, file_id(CELLAR))
            none_names(found, [then])
        found = await seen.every(NEW, file_id(CELLAR))
        assert any(link(rig, head).encode() in body for body in found[:3])
        result = await cited(seen, NEW, CELLAR)
        assert result["citation"]["link"] == link(rig, head)
        assert TEXT.decode().strip() in result["content"]
        # search and related cite the same place
        searched = found[6:9]
        related = found[9:]
        for body in searched:
            assert link(rig, head).encode() in body
        for body in related:
            assert link(rig, head, README).encode() in body
    assert at_commit(remote, head, CELLAR) == TEXT
    assert not reaches(remote, then, head)


# --- criteria 2 and 4: an older revision ----------------------------------------------------------


@pytest.mark.parametrize("change", CHANGES)
async def test_an_older_revision_names_no_commit_that_is_gone(rig: OrgRig, change: str) -> None:
    """Red on main. Whoever joins a principal that was named already, and whoever was in it, get the
    older text; after the next sync without the commit of that text, after the reconcile that the
    sync asked for without any commit that is gone."""
    remote = rig.remotes.paths[ALPHA]
    ext = file_id(CELLAR)
    then = await push(rig, {README: INDEX, CELLAR: WAS, SECRET: HIDDEN}, MESSAGE)
    await passes(rig)
    older = paths.revision(paths.blob_id(WAS, 40))
    between = await push(rig, {CELLAR: NOW})
    await passes(rig)
    assert await asked(rig) == []
    async with answers(rig) as seen:
        before = await cited(seen, JOINED, CELLAR, older)
        assert before["citation"]["link"] == link(rig, then)
        head = await changed(rig, change, {README: INDEX, CELLAR: NOW})
        rig.model.touch()
        await rig.sync()
        await derived(rig)
        ((state, _),) = await asked(rig)  # no hand starts it
        assert state == "queued"
        after_sync = await cited(seen, JOINED, CELLAR, older)
        assert then not in after_sync["citation"]["link"]
        await rig.reconcile()
        await derived(rig)
        after = await cited(seen, JOINED, CELLAR, older)
        assert after["citation"]["link"] == link(rig, head)
        none_names(await seen.read(JOINED, ext, older), [then, between])
        for name in ("content", "warnings"):
            assert after[name] == before[name]
        for name in ("revision", "revision_id", "captured_at"):
            assert after["citation"][name] == before["citation"][name]
        # A former revision that is stored after the rewrite has its own commit.
        current = paths.revision(paths.blob_id(NOW, 40))
        await push(rig, {CELLAR: LATER})
        await passes(rig)
        stored = await cited(seen, JOINED, CELLAR, current)
        assert stored["citation"]["link"] == link(rig, head)
    assert at_commit(remote, head, CELLAR) == NOW


# --- criterion 3: what was removed ----------------------------------------------------------------


async def removed_items(rig: OrgRig, then: str) -> set[str]:
    live = await rig.live()
    return live & {file_id(SECRET), paths.commit_id(ALPHA, then)}


@pytest.mark.parametrize("how", ["related", "unrelated", "failed_pass", "many_commits"])
async def test_what_was_removed_is_deleted_by_the_reconcile_the_sync_asks_for(
    rig: OrgRig, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ext = file_id(SECRET)
    if how == "many_commits":
        for number in range(101):
            await push(rig, {README: INDEX, CELLAR: TEXT, b"n.md": f"{number}\n".encode()})
    then = await push(rig, {README: INDEX, CELLAR: TEXT, SECRET: HIDDEN}, MESSAGE)
    await passes(rig)
    both = {ext, paths.commit_id(ALPHA, then)}
    assert await removed_items(rig, then) == both
    await changed(rig, "unrelated" if how == "unrelated" else "rewritten", KEPT)
    rig.model.touch()
    if how == "failed_pass":  # the mirror has moved, and the batch ends with an error
        real = change_keys.chain_keys

        async def broken(*args: Any) -> Any:
            monkeypatch.setattr(changes_pass, "chain_keys", real)
            raise RuntimeError("synthetic")

        monkeypatch.setattr(changes_pass, "chain_keys", broken)
        with pytest.raises(Exception, match="the connector failed"):
            await rig.sync()
    await rig.sync()
    await derived(rig)
    # The sync deletes what it sees, and it sees a removed file where it knew the former head.
    kept = {
        "related": {paths.commit_id(ALPHA, then)},
        "many_commits": {paths.commit_id(ALPHA, then)},
    }
    assert await removed_items(rig, then) == kept.get(how, both)
    ((state, _),) = await asked(rig)
    assert state == "queued"
    await rig.reconcile()
    await derived(rig)
    assert await removed_items(rig, then) == set()
    async with answers(rig) as seen:
        for item in both:
            asset = await seen.asset(item)
            gone = await seen.mcp.direct(f"/read/{asset}", seen.mcp.bearer(JOINED))
            assert gone.status_code == 404
        for body in await seen.every(JOINED, file_id(CELLAR)):
            assert HIDDEN.strip() not in body
            assert then.encode() not in body


async def test_an_ordinary_push_asks_for_no_reconcile(rig: OrgRig) -> None:
    """A push, a merge and a push of 101 commits; older revisions keep their commits."""
    remote = rig.remotes.paths[ALPHA]
    then = await push(rig, {README: INDEX, CELLAR: WAS})
    await passes(rig)
    older = paths.revision(paths.blob_id(WAS, 40))
    await push(rig, {CELLAR: NOW})
    await passes(rig)
    async with answers(rig) as seen:
        kept = (await cited(seen, JOINED, CELLAR, older))["citation"]["link"]
        assert kept == link(rig, then)
        for number in range(101):
            await push(rig, {b"n.md": f"{number}\n".encode()})
        await passes(rig)
        side = git_in(remote, "commit-tree", f"{then}^{{tree}}", "-p", then, "-m", "side")
        tip = git_in(remote, "rev-parse", "main").stdout.decode().strip()
        merged = git_in(
            remote,
            "commit-tree",
            f"{tip}^{{tree}}",
            "-p",
            tip,
            "-p",
            side.stdout.decode().strip(),
            "-m",
            "merge",
        )
        git_in(remote, "update-ref", "refs/heads/main", merged.stdout.decode().strip())
        await passes(rig)
        assert await asked(rig) == []
        assert (await cited(seen, JOINED, CELLAR, older))["citation"]["link"] == kept
