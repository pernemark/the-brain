"""M05-17 criteria 2 to 6 through the engine's sync and reconcile, on real PostgreSQL: items that
reconcile deleted and that the source shows again unchanged are live after the next sync, and an
unchanged item is not read again. Visibility is decided only through ``brain.permissions``.
Synthetic data only."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import psycopg
import pytest

from brain.connectors.github import GitHubConnector, changes_pass
from brain.connectors.github import git_path_policy as paths
from brain.core import reconcile
from brain.core.connector_api import ChangeBatch, Checkpoint, Source
from brain.core.reconcile_write import Unit, Writer, write_unit
from brain.permissions import collection_states
from tests.connectors.github import test_repository_cycles as cycles
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import OrgRig
from tests.connectors.github.org_fake import ALPHA, ZETA
from tests.connectors.github.org_git import GONE

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
ISSUE, PULL = f"{ITEM}/issue/1", f"{ITEM}/pull/2"
GRANTED = {f"repo/{ALPHA}": team(10), f"repo/{ZETA}": team(30)}
Reads = list[tuple[str, str]]
engine_url, rig, reads = cycles.engine_url, cycles.rig, cycles.reads  # fixtures


@pytest.fixture
def batches(monkeypatch: pytest.MonkeyPatch) -> list[ChangeBatch]:
    """Every batch the connector returns."""
    found: list[ChangeBatch] = []
    changes = GitHubConnector.changes

    async def spied(
        self: GitHubConnector, source: Source, checkpoint: Checkpoint | None
    ) -> ChangeBatch:
        batch = await changes(self, source, checkpoint)
        found.append(batch)
        return batch

    monkeypatch.setattr(GitHubConnector, "changes", spied)
    return found


def git_ids(batches: list[ChangeBatch]) -> set[str]:
    """The files and commits of ``ALPHA`` that ``batches`` report."""
    ids = {change.external_id for batch in batches for change in batch.changes}
    return {i for i in ids if i.startswith((f"{ITEM}/file/", f"{ITEM}/commit/"))}


async def logged(rig: OrgRig) -> int:
    count: int = await rig.one(
        "SELECT count(*) FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s",
        rig.source_id,
    )
    return count


async def no_churn(rig: OrgRig, reads: Reads) -> None:
    """Criterion 5: a sync with no source change reads nothing and logs nothing, and again after
    a reconcile."""
    for reconciled in (False, True):
        if reconciled:
            await rig.reconcile()
        rows = await logged(rig)
        reads.clear()
        await rig.sync()
        assert reads == []
        assert await logged(rig) == rows


@pytest.mark.parametrize("way", ["unlisted", "has_issues"])
async def test_a_thread_comes_back(rig: OrgRig, reads: Reads, way: str) -> None:
    """Criterion 2."""
    alpha = rig.model.repos[ALPHA]
    await rig.sync()
    issue = alpha.threads[1]
    if way == "unlisted":
        del alpha.threads[1]
    else:
        alpha.has_issues = False
    await rig.reconcile()
    assert (await rig.asset(ISSUE))[2] is True
    assert (await rig.asset(PULL))[2] is False
    assert not await rig.visible(ISSUE, team(10))

    alpha.threads[1] = issue
    alpha.has_issues = True
    evidence = len(await rig.evidence_rows(ISSUE))
    reads.clear()
    await rig.sync()
    assert reads == [("fetch", ISSUE), ("permissions", ISSUE)]
    assert len(await rig.evidence_rows(ISSUE)) == evidence + 1
    assert (await rig.asset(ISSUE))[2] is False
    assert (await rig.changes(ISSUE))[-1][0] == "restored"
    assert await rig.visible(ISSUE, team(10))
    assert not await rig.visible(ISSUE)
    assert not await rig.visible(ISSUE, user(99), team(99))
    await no_churn(rig, reads)


@pytest.mark.parametrize("per_batch", [1, 2, 3, 500])
async def test_a_repository_comes_back(
    rig: OrgRig,
    reads: Reads,
    batches: list[ChangeBatch],
    monkeypatch: pytest.MonkeyPatch,
    per_batch: int,
) -> None:
    """Criterion 3. The state before comes from syncs, so it holds the available items only."""
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", per_batch)
    await rig.sync()
    rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    await rig.sync()  # two commits
    before = {repo: await rig.live(repo) for repo in GRANTED}
    for form, count in (("/file/", 5), ("/commit/", 2), ("/issue/", 1), ("/pull/", 1)):
        assert len([item for item in before[ITEM] if form in item]) == count, form
    away = {number: rig.model.repos.pop(number) for number in (ALPHA, ZETA)}
    await rig.reconcile()
    assert await rig.live(ITEM) == await rig.live(f"repo/{ZETA}") == set()

    rig.model.repos.update(away)
    batches.clear()
    await rig.sync()
    for repo, grant in GRANTED.items():
        assert await rig.live(repo) == before[repo]
        for item in sorted(before[repo]):
            assert await rig.visible(item, grant), item
            assert not await rig.visible(item), item
            assert not await rig.visible(item, user(99), team(99)), item
    ends = [batch.next_checkpoint.value for batch in batches]
    assert (f"v3:repo:{ALPHA}:full" in ends) == (per_batch == 1)
    assert any(end.startswith(f"v3:git:{ALPHA}:") and end.endswith(":0:full") for end in ends)
    await no_churn(rig, reads)


async def part_reconciled(rig: OrgRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reconcile that fails after it deleted the repository item of ``ALPHA`` and before the
    rest of its items: one item per write transaction, the first of the rest raises."""

    async def failing(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
        if unit.delete and unit.external_id.startswith(f"{ITEM}/"):
            raise RuntimeError("synthetic")
        await write_unit(w, conn, unit)

    env = rig.env
    rig.env = replace(env, settings=env.settings.model_copy(update={"sync_batch_size": 1}))
    with monkeypatch.context() as patch:
        patch.setattr(reconcile, "write_unit", failing)
        with pytest.raises(RuntimeError, match="synthetic"):
            await rig.reconcile()
    rig.env = env


async def test_moved_while_away(rig: OrgRig, reads: Reads, monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 4: the diff's deletions are still reported when the list is full."""
    gone, alone = paths.file_id(ALPHA, GONE), paths.file_id(ALPHA, b"data.bin")
    await rig.sync()
    before = await rig.live(f"{ITEM}/")
    alpha = rig.model.repos.pop(ALPHA)
    await part_reconciled(rig, monkeypatch)
    assert (await rig.asset(ITEM))[2] is True
    assert await rig.live(f"{ITEM}/") == before >= {gone, alone}

    rig.model.repos[ALPHA] = alpha
    rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    reads.clear()
    await rig.sync()
    assert (await rig.asset(ITEM))[2] is False
    assert (await rig.asset(gone))[2] is True
    assert not await rig.visible(gone, team(10))
    assert (await rig.asset(alone))[2] is False
    assert await rig.visible(alone, team(10))
    assert ("permissions", alone) in reads  # the full list, not only the diff
    await no_churn(rig, reads)


async def test_a_retired_collection_is_not_listed_in_full(
    rig: OrgRig, batches: list[ChangeBatch]
) -> None:
    """Criterion 6."""
    await rig.sync()
    before = await rig.live(ITEM)
    alpha = rig.model.repos.pop(ALPHA)
    await rig.reconcile()
    collection = await rig.one(
        "SELECT id FROM collections WHERE source_id = %s AND external_id = %s", rig.source_id, ITEM
    )
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        assert await collection_states.retire(conn, collection) is not None
        rig.model.repos[ALPHA] = alpha
        for _ in range(2):
            batches.clear()
            await rig.sync()
            assert any(c.external_id == ITEM for batch in batches for c in batch.changes)
            assert git_ids(batches) == set()
            assert await rig.live(ITEM) == set()
        assert await collection_states.reinstate(conn, collection) is True
    await rig.sync()
    assert await rig.live(ITEM) == before
