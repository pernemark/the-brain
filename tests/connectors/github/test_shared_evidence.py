"""M05-22 criteria 5, 7, 9 and 11 through the engine: a reconcile whose items share the reads of
their repository's evidence.

Real PostgreSQL, the real queue, worker and handlers over the synthetic organisation. Visibility is
decided only through ``brain.permissions``. The clock by which evidence is shared is the test's.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.connectors.github import GitHubConnector, kept_evidence
from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.kept_evidence import EVIDENCE_MAX_AGE
from brain.core.connector_api import ItemRef, PermissionEvidence, Source
from brain.core.item_writes import hide_item
from brain.testing import services
from brain.testing.fake_git import Content, add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.github.app_support import captured_logs
from tests.connectors.github.budget_support import (
    Budget,
    attempt,
    complete_job,
    enqueue,
    nothing_failed,
    outcome,
)
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, ORG
from tests.connectors.github.rest_support import TOKEN

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
TEAM = team(10)
Before = Callable[[], Awaitable[None]]


@dataclass
class Steps:
    """The time by which evidence is shared: ``step`` seconds pass at each ``permissions()``.
    ``read`` holds the items in order with their time, and ``before`` what runs once before one."""

    step: float = 0.0
    now: float = 1000.0
    read: list[tuple[str, float]] = field(default_factory=list)
    before: dict[str, Before] = field(default_factory=dict)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = SimpleNamespace(monotonic=lambda: self.now)
        monkeypatch.setattr(kept_evidence, "time", clock)
        original, steps = GitHubConnector.permissions, self

        async def timed(self: GitHubConnector, source: Source, ref: ItemRef) -> PermissionEvidence:
            act = steps.before.pop(ref.external_id, None)
            if act is not None:
                await act()
            steps.now += steps.step
            steps.read.append((ref.external_id, steps.now))
            return await original(self, source, ref)

        monkeypatch.setattr(GitHubConnector, "permissions", timed)


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path / "rig", monkeypatch, only=(ALPHA,)) as made:
        made.transport.page = 100
        yield made


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> Steps:
    made = Steps()
    made.install(monkeypatch)
    return made


def names(count: int) -> list[bytes]:
    return [f"many/f{n:04d}.md".encode() for n in range(count)]


def file(name: bytes) -> str:
    return paths.file_id(ALPHA, name)


async def push(rig: OrgRig, *commits: dict[bytes, Content | None]) -> str:
    return (await add_commits(rig.remotes.paths[ALPHA], list(commits)))[-1]


async def read_at(rig: OrgRig, name: str) -> datetime:
    found: datetime = await rig.one(
        "SELECT e.read_at FROM assets a JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        name,
    )
    return found


async def edited(rig: OrgRig, files: list[bytes]) -> None:
    """``files`` as a sync left them, and 20 of them pushed again since."""
    await push(rig, dict.fromkeys(files, b"first\n"))
    await rig.sync()
    await push(rig, {name: b"edited " + name for name in files[:: len(files) // 20]})


async def test_a_private_repository_of_a_thousand_files(rig: OrgRig, steps: Steps) -> None:
    """Criterion 9, with 20 files to fetch, at two files a second. Mutation: nothing shared."""
    files = names(1000)
    await edited(rig, files)
    steps.step = 0.5
    budget = Budget(rig, size=500, left=500)
    rig.transport.limited = budget.meets
    before = len(rig.transport.sent)
    with captured_logs() as logs:
        await complete_job(rig, budget, await enqueue(rig, "reconcile", budget.now))
    assert budget.met == 0
    spent = len(rig.transport.sent) - before
    # 20 files fetched and read for themselves; else a read a minute, and after each of those 20
    assert spent <= 20 * (1 + 2 * 5) + 60
    assert await rig.current_revision(file(files[0])) != await rig.current_revision(file(files[1]))

    rows = [
        *await rig.rows("SELECT row_to_json(r)::text FROM sync_runs r"),
        *await rig.rows("SELECT row_to_json(j)::text FROM jobs j"),
    ]
    text = " ".join([*(row[0] for row in rows), logs.getvalue()])
    for secret in (TOKEN, ORG, TEAM, user(7), "github:"):  # criterion 11
        assert secret not in text


async def test_the_end_is_that_of_a_twin_that_shares_nothing(
    rig: OrgRig, steps: Steps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 9, with 100 files (each is treated alike, and the twin reads each for itself)."""
    files = names(100)
    await edited(rig, files)
    before = len(rig.transport.sent)
    await rig.reconcile()
    assert len(rig.transport.sent) - before < 300
    monkeypatch.setattr(kept_evidence, "EVIDENCE_MAX_AGE", -1.0)
    with temporary_database(services.database_url()) as url:
        async with org_rig(url, tmp_path / "twin", monkeypatch, only=(ALPHA,)) as twin:
            twin.transport.page = 100
            await edited(twin, files)
            before = len(twin.transport.sent)
            await twin.reconcile()
            assert len(twin.transport.sent) - before > 5 * 100
            assert await outcome(twin) == await outcome(rig)


async def test_a_loss_during_the_reconcile_is_seen_a_minute_later(
    rig: OrgRig, steps: Steps
) -> None:
    """Criterion 9. Mutation: the age ignored."""
    files = names(130)
    await push(rig, dict.fromkeys(files, b"first\n"))
    await rig.sync()
    steps.step, steps.read = 1.0, []
    lost_at: list[float] = []

    async def revoke() -> None:
        rig.model.repos[ALPHA].teams = []
        lost_at.append(steps.now)

    steps.before[file(files[50])] = revoke
    await rig.reconcile()
    await nothing_failed(rig)
    late = [name for name, at in steps.read if at > lost_at[0] + EVIDENCE_MAX_AGE]
    soon = [name for name, at in steps.read if lost_at[0] < at <= lost_at[0] + EVIDENCE_MAX_AGE]
    assert len(late) > 10
    for name in late:
        principals = (await rig.current_evidence(name))[1]
        assert TEAM not in principals
        assert user(7) in principals
    assert not await rig.visible(late[0], TEAM)
    assert any([await rig.visible(name, TEAM) for name in soon])
    await rig.reconcile()
    assert not any([await rig.visible(name, TEAM) for name in soon])


async def test_a_newer_read_of_a_sync_stays(rig: OrgRig, steps: Steps) -> None:
    """Criterion 9: the reconcile's shared read is older than what a sync recorded meanwhile, with
    the new content."""
    files = names(4)
    await push(rig, dict.fromkeys(files, b"first\n"))
    await rig.sync()
    steps.read = []
    changed = file(files[2])
    recorded: list[datetime] = []

    async def sync_in_between() -> None:
        rig.model.repos[ALPHA].teams = []
        await push(rig, {files[2]: b"second\n"})
        await rig.sync()
        recorded.append(await read_at(rig, changed))
        assert not await rig.visible(changed, TEAM)

    steps.before[changed] = sync_in_between
    await rig.reconcile()
    assert await read_at(rig, changed) == recorded[0]
    assert len(await rig.evidence_rows(changed)) == 3  # the reconcile's is stored, not current
    assert not await rig.visible(changed, TEAM)
    assert await rig.visible(changed, user(7))


async def test_the_repository_item_between_two_files(rig: OrgRig, steps: Steps) -> None:
    """Criterion 7. Mutation: the drop at a ``repo`` item left out."""
    files = names(2)
    await push(rig, dict.fromkeys(files, b"first\n"))
    await rig.sync()
    first, second = file(files[0]), file(files[1])
    rig.model.touch()
    await rig.sync()  # the evidence of the repository item is newer than that of the first file
    await push(rig, {files[1]: b"second\n"})
    await rig.sync()  # and that of the second file is the newest
    steps.read = []

    async def revoke() -> None:
        rig.model.repos[ALPHA].teams = []

    steps.before[ITEM] = revoke
    await rig.reconcile()
    order = [name for name, _ in steps.read]
    assert order.index(first) < order.index(ITEM) < order.index(second)
    assert await rig.visible(first, TEAM)  # until its next read
    for name in (ITEM, second):
        assert not await rig.visible(name, TEAM)
        assert await rig.visible(name, user(7))


async def test_an_item_hidden_meanwhile_stays_hidden(rig: OrgRig, steps: Steps) -> None:
    """Criterion 5: M05-21 decision 1 for an item that takes a shared read."""
    files = names(3)
    await push(rig, dict.fromkeys(files, b"first\n"))
    await rig.sync()
    hidden = file(files[2])

    async def hide() -> None:
        await hide_item(rig.env.connect, rig.env.clock, rig.source_id, hidden)

    steps.before[hidden] = hide
    before = len(rig.transport.sent)
    now = Budget(rig, 0, 0).now
    job = await attempt(rig, await enqueue(rig, "reconcile", now), now)
    assert job.state == "succeeded"
    assert len(rig.transport.sent) - before < 5 * 5
    assert not await rig.visible(hidden, TEAM, user(7))
    assert await rig.visible(file(files[1]), TEAM)
    assert (await rig.runs())[-1][2]["left_hidden"] == 1
