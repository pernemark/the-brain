"""M05-19 criteria 1 to 5 and 7 through the engine's sync and reconcile, on real PostgreSQL: a
repository that the organisation lists while its record answers 404 does not stop the others, and
comes back. Visibility is decided only through ``brain.permissions``. Synthetic data only."""

from __future__ import annotations

import pytest

from brain.connectors.github import GitHubConnector, changes_pass
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    FetchedItem,
    ItemRef,
    MirrorFailed,
    MirrorStore,
    Source,
)
from brain.testing.fake_git import Content
from tests.connectors.github import test_repository_cycles as cycles
from tests.connectors.github.git_support import SyncRecorder, git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import OrgRig
from tests.connectors.github.org_fake import ALPHA, BETA, DELTA, EPSILON, ETA, FETCHING, GAMMA, ZETA
from tests.connectors.github.org_git import EDITED, FIRST, GONE, LONG

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
engine_url, rig = cycles.engine_url, cycles.rig  # fixtures


@pytest.fixture(autouse=True)
def fetching(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic API can tell the requests of ``fetch`` (``GitHubModel.fetch_404``)."""
    fetch = GitHubConnector.fetch

    async def fetched(self: GitHubConnector, source: Source, ref: ItemRef) -> FetchedItem:
        token = FETCHING.set(True)
        try:
            return await fetch(self, source, ref)
        finally:
            FETCHING.reset(token)

    monkeypatch.setattr(GitHubConnector, "fetch", fetched)


@pytest.fixture(autouse=True)
def ends(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The checkpoints the connector returned in this run. One that occurs twice fails the run,
    so a run without end fails too."""
    found: list[str] = []
    changes = GitHubConnector.changes

    async def spied(
        self: GitHubConnector, source: Source, checkpoint: Checkpoint | None
    ) -> ChangeBatch:
        if checkpoint is None or checkpoint.value == "v3:start":
            found.clear()
        batch = await changes(self, source, checkpoint)
        assert batch.next_checkpoint.value not in found, "a checkpoint occurs twice in the run"
        found.append(batch.next_checkpoint.value)
        return batch

    monkeypatch.setattr(GitHubConnector, "changes", spied)
    return found


def files(*commits: dict[bytes, Content]) -> set[bytes]:
    """The paths at the head after ``commits`` that ``fetch`` serves (a digest id never is)."""
    held: dict[bytes, Content] = {}
    for commit in commits:
        held |= commit
    return {path for path, content in held.items() if content is not None and path != LONG}


def shown(rig: OrgRig, *heads: str) -> set[str]:
    """Every available item of ``ALPHA`` after the commits named in ``heads``."""
    commits = {"first": FIRST, "edit": EDITED}
    return {
        ITEM,
        f"{ITEM}/issue/1",
        f"{ITEM}/pull/2",
        *(paths.file_id(ALPHA, path) for path in files(*(commits[head] for head in heads))),
        *(paths.commit_id(ALPHA, rig.remotes.alpha[head]) for head in heads),
    }


def others(rig: OrgRig) -> set[str]:
    """Every available item of the repositories after ``ALPHA``."""
    synced = (BETA, GAMMA, DELTA, ETA, ZETA)
    return {
        f"repo/{EPSILON}",
        f"repo/{ETA}/issue/1",
        f"repo/{ZETA}/issue/1",
        *(f"repo/{number}" for number in synced),
        *(f"repo/{number}/file/README.md" for number in synced),
        *(paths.commit_id(number, rig.remotes.heads[number]) for number in synced),
    }


async def is_back(rig: OrgRig, expected: set[str]) -> None:
    """Criterion 4: within two syncs, every item is live, and visible only to a granted subject."""
    for _ in range(2):
        await rig.sync()
    assert await rig.live(ITEM) >= expected
    for item in sorted(expected):
        assert await rig.visible(item, team(10)), item
        assert not await rig.visible(item), item
        assert not await rig.visible(item, user(99), team(99)), item


@pytest.mark.parametrize("reconciled", [True, False])
@pytest.mark.parametrize("synced", [False, True])
@pytest.mark.parametrize("git_answers", [True, False])
async def test_gone_on_every_read(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, git_answers: bool, synced: bool, reconciled: bool
) -> None:
    """Criteria 1 and 4."""
    if synced:
        await rig.sync()
        assert await rig.live(ITEM) == shown(rig, "first")
    with monkeypatch.context() as patch:
        if not git_answers:

            async def before(_store: MirrorStore, key: str) -> None:
                if key == f"r{ALPHA}":
                    raise MirrorFailed("not_found")

            SyncRecorder(before=before).install(patch)
        rig.model.record_404.add(ALPHA)
        await rig.sync()
        assert await rig.live() >= others(rig)
        if reconciled:
            await rig.reconcile()
            assert await rig.live(ITEM) == set()
            assert await rig.live() >= others(rig)
    rig.model.record_404.clear()
    await is_back(rig, shown(rig, "first"))


@pytest.mark.parametrize("per_batch", [1, 2, 500])
@pytest.mark.parametrize("synced", [False, True])
async def test_gone_in_fetch_only(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, synced: bool, per_batch: int
) -> None:
    """Criteria 2, 3 and 4: the Git list has seven entries, so 1 and 2 page it."""
    heads = ["first"]
    if synced:
        await rig.sync()
        rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
        heads.append("edit")
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", per_batch)
    rig.model.fetch_404.add(ALPHA)
    await rig.sync()
    assert await rig.live() >= others(rig)
    rig.model.fetch_404.clear()
    await is_back(rig, shown(rig, *heads))


async def test_a_file_removed_while_away_waits_for_reconcile(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5: the accepted residual. The repository item changes in the same pass, and its
    ``fetch``, the first of the run, removes the mirror before the Git list is read."""
    removed = paths.file_id(ALPHA, GONE)
    await rig.sync()
    asked: list[str] = []
    fetch = GitHubConnector.fetch

    async def spied(self: GitHubConnector, source: Source, ref: ItemRef) -> FetchedItem:
        asked.append(ref.external_id)
        return await fetch(self, source, ref)

    monkeypatch.setattr(GitHubConnector, "fetch", spied)
    rig.model.repos[ALPHA].archived = True
    rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    rig.model.fetch_404.add(ALPHA)
    await rig.sync()
    assert asked == [ITEM]
    rig.model.fetch_404.clear()
    await rig.sync()
    assert removed not in asked
    assert paths.file_id(ALPHA, b"added.md") in asked
    assert (await rig.asset(removed))[2] is False
    assert not await rig.visible(removed)
    assert not await rig.visible(removed, user(99), team(99))
    await rig.reconcile()
    assert (await rig.asset(removed))[2] is True
    assert not await rig.visible(removed, team(10))


async def test_gone_at_the_threads_of_a_first_reconcile(rig: OrgRig) -> None:
    """Criterion 7: the catalog never held the repository, so nothing there says that it returned.
    ``discover`` removed the mirror it had just synced, so the next sync lists every file."""

    async def gone_at_threads(url: str) -> None:
        if f"/repositories/{ALPHA}/issues" in url:
            rig.model.record_404.add(ALPHA)

    rig.transport.hook = gone_at_threads
    await rig.reconcile()
    assert rig.model.record_404 == {ALPHA}
    assert await rig.live(ITEM) == set()
    assert await rig.live() >= others(rig)
    rig.transport.hook = None
    rig.model.record_404.clear()
    await rig.sync()
    assert await rig.live(ITEM) >= shown(rig, "first")
