"""M05-16 criteria 2 to 5 through the engine's sync and reconcile, on real PostgreSQL: a
repository state that returns is applied, and an unchanged repository is not read again. The
synthetic source never moves ``updated_at`` or ``pushed_at`` here (``GitHubModel.touch`` is not
called). Visibility is decided only through ``brain.permissions``. Synthetic data only."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import GitHubConnector
from brain.core.connector_api import FetchedItem, ItemRef, PermissionEvidence, Source
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.cycle_support import REPO, Cycle, cycle
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import evidence, team, user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA
from tests.connectors.github.test_default_branch_switch import two_branches

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
PRIVATE = sorted(evidence()[ALPHA])


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def built(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Cycle]:
    async with cycle(engine_url, tmp_path, monkeypatch) as made:
        yield made


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch) as made:
        made.remotes.push(ALPHA, made.remotes.alpha["first"])
        yield made


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every ``fetch`` and ``permissions`` call of the connector: (method, external id)."""
    calls: list[tuple[str, str]] = []
    fetch, permissions = GitHubConnector.fetch, GitHubConnector.permissions

    async def fetched(self: GitHubConnector, source: Source, ref: ItemRef) -> FetchedItem:
        calls.append(("fetch", ref.external_id))
        return await fetch(self, source, ref)

    async def read(self: GitHubConnector, source: Source, ref: ItemRef) -> PermissionEvidence:
        calls.append(("permissions", ref.external_id))
        return await permissions(self, source, ref)

    monkeypatch.setattr(GitHubConnector, "fetch", fetched)
    monkeypatch.setattr(GitHubConnector, "permissions", read)
    return calls


def view_of(branch: str) -> str:
    text = (
        f"Repository: synthetic-org/synthetic-repo-{REPO}\nDefault branch: {branch}\n"
        f"Visibility: private\nArchived: no\n\nSynthetic repository {REPO}"
    )
    return sha256(text.encode()).hexdigest()


async def last_counts(rig: Any) -> dict[str, Any]:
    counts: dict[str, Any] = (await rig.runs())[-1][2]
    return counts


async def test_the_first_view_returns(built: Cycle) -> None:
    """Criterion 2."""
    item = f"repo/{REPO}"
    await two_branches(built.remote)
    states: list[tuple[str, str]] = []
    for number, branch in enumerate(("main", "dev", "main"), start=1):
        built.default_branch(branch)
        await built.rig.sync()
        assert (await last_counts(built.rig)).get("replayed", 0) == 0
        assert len(await built.keys(item)) == number
        stored = await built.rig.one(
            "SELECT r.source_revision, r.content_hash FROM assets a JOIN asset_revisions r "
            "ON r.id = a.current_revision_id WHERE a.source_id = %s AND a.external_id = %s",
            built.rig.source_id,
            item,
        )
        assert stored[1] == view_of(branch)
        states.append(tuple(stored))
    assert states[0] == states[2] != states[1]


async def test_private_public_private(rig: OrgRig) -> None:
    """Criterion 3: the wider evidence does not outlive the pass that sees the return."""
    await rig.sync()
    status, principals = await rig.current_evidence(ITEM)
    assert (status, sorted(principals)) == ("known", PRIVATE)
    assert not await rig.visible(ITEM)

    rig.model.repos[ALPHA].visibility = "public"
    await rig.sync()
    assert await rig.current_evidence(ITEM) == ("known", ["public"])
    assert await rig.visible(ITEM)

    rig.model.repos[ALPHA].visibility = "private"
    await rig.sync()
    status, principals = await rig.current_evidence(ITEM)
    assert (status, sorted(principals)) == ("known", PRIVATE)
    assert not await rig.visible(ITEM)
    assert not await rig.visible(ITEM, user(99), team(99))
    assert await rig.visible(ITEM, team(10))
    keys = [key for _, key in await rig.changes(ITEM)]
    assert len(keys) == len(set(keys)) == 3


async def test_unchanged_repositories_are_not_read(
    rig: OrgRig, reads: list[tuple[str, str]]
) -> None:
    """Criterion 4: after a sync, after a chained key, and after a reconcile wrote the item."""
    items = [f"repo/{number}" for number in rig.model.repos]

    async def quiet() -> None:
        logged = {item: await rig.changes(item) for item in items}
        reads.clear()
        await rig.sync()
        assert [call for call in reads if call[1] in items] == []
        assert {item: await rig.changes(item) for item in items} == logged

    await rig.sync()
    assert {call for call in reads if call[1] == ITEM} == {("fetch", ITEM), ("permissions", ITEM)}
    await quiet()

    rig.model.repos[ALPHA].visibility = "public"
    await rig.sync()
    assert (await rig.changes(ITEM))[-1][1].startswith("gh2:")
    await quiet()

    rig.model.repos[ALPHA].visibility = "private"
    await rig.reconcile()
    assert (await rig.changes(ITEM))[-1][1].startswith("reconcile:")
    await quiet()


async def test_deleted_and_back(rig: OrgRig) -> None:
    """Criterion 5: listed again in the state it had before reconcile deleted it."""
    await rig.sync()
    alpha = rig.model.repos.pop(ALPHA)
    await rig.reconcile()
    assert (await rig.asset(ITEM))[2] is True
    assert not await rig.visible(ITEM, team(10))

    rig.model.repos[ALPHA] = alpha
    await rig.sync()
    assert (await rig.asset(ITEM))[2] is False
    assert (await rig.changes(ITEM))[-1][0] == "restored"
    status, principals = await rig.current_evidence(ITEM)
    assert (status, sorted(principals)) == ("known", PRIVATE)
    assert await rig.visible(ITEM, team(10))
    assert not await rig.visible(ITEM)
