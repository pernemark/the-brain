"""M05-23 criteria 1 to 5 and 9 through the engine's sync and reconcile, on real PostgreSQL: a
repository that the organisation lists while its record answers 403 does not stop the others, its
items are hidden and not deleted, and it comes back. Visibility is decided only through
``brain.permissions``. Synthetic data only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from brain.connectors.github import GitHubConnector, ListingUnavailable, changes_pass
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import ItemRef, MirrorFailed, MirrorStore, PermissionEvidence, Source
from tests.connectors.github import test_repository_cycles as cycles
from tests.connectors.github.git_support import SyncRecorder, git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import OrgRig
from tests.connectors.github.org_fake import ALPHA, EPSILON, ETA, ZETA
from tests.connectors.github.org_git import GONE
from tests.connectors.github.test_gone_cycles import ITEM, others, shown

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

engine_url, rig = cycles.engine_url, cycles.rig  # fixtures
Revisions = dict[str, list[tuple[str, str, str | None]]]


async def revisions(rig: OrgRig) -> Revisions:
    return {item: await rig.revisions(item) for item in await rig.live(ITEM)}


async def partial(rig: OrgRig) -> bool:
    return bool(
        await rig.one("SELECT partial FROM coverage_sources WHERE source_id = %s", rig.source_id)
    )


async def assert_hidden(rig: OrgRig) -> None:
    """No item of ``ALPHA`` is visible to anyone, a granted subject included."""
    for item in sorted(await rig.live(ITEM)):
        for granted in ((), (team(10),), (user(7),), (user(8),), (user(9),)):
            assert not await rig.visible(item, *granted), item


async def assert_back(rig: OrgRig, *heads: str) -> None:
    """Criteria 4 and 5: one sync and one reconcile after the record answers again."""
    await rig.sync()
    assert not await partial(rig)
    await rig.reconcile()
    assert not await partial(rig)
    expected = shown(rig, *heads)
    assert await rig.live(ITEM) >= expected
    for item in sorted(expected):
        assert (await rig.current_revision(item))[1] == "fetched", item
        assert await rig.visible(item, team(10)), item
        assert not await rig.visible(item), item
        assert not await rig.visible(item, user(99), team(99)), item


def denied_from(rig: OrgRig, part: str) -> Callable[[str], Awaitable[None]]:
    """A transport hook: ``ALPHA`` is denied from the first request of its ``part`` on."""

    async def hook(url: str) -> None:
        if f"/repositories/{ALPHA}/{part}" in url:
            rig.model.denied.add(ALPHA)

    return hook


def mirror_dirs(tmp_path: Path) -> list[Path]:
    return [path for path in (tmp_path / "mirrors").rglob(f"r{ALPHA}*") if path.is_dir()]


@pytest.mark.parametrize("synced", [True, False])
@pytest.mark.parametrize("git_says", [None, "denied", "not_found"])
async def test_denied_on_every_read(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch, git_says: str | None, synced: bool
) -> None:
    """Criteria 1, 2, 4 and 5."""
    if synced:
        await rig.sync()
        assert await rig.live(ITEM) == shown(rig, "first")
        assert await rig.visible(f"repo/{ZETA}", user(7))
        assert not await partial(rig)
        rig.model.touch()  # so that every repository and thread has a change to report
    before = await revisions(rig)
    with monkeypatch.context() as patch:
        if git_says is not None:

            async def deny(_store: MirrorStore, key: str) -> None:
                if key == f"r{ALPHA}":
                    raise MirrorFailed(git_says or "")

            SyncRecorder(before=deny).install(patch)
        rig.model.denied.add(ALPHA)
        await rig.sync()
        assert await partial(rig)
        assert await revisions(rig) == before  # none deleted, none new
        assert await rig.live() >= others(rig)

        del rig.model.repos[ETA].threads[1]
        rig.model.repos[ZETA].collaborators.remove(7)
        await rig.reconcile()
        assert await partial(rig)
        assert await revisions(rig) == before
        await assert_hidden(rig)
        assert (await rig.asset(f"repo/{ETA}/issue/1"))[2] is True
        assert not await rig.visible(f"repo/{ZETA}", user(7))
        assert await rig.visible(f"repo/{ZETA}", team(30))
    rig.model.denied.clear()
    rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    await assert_back(rig, "first", "edit")
    if synced:
        assert (await rig.asset(paths.file_id(ALPHA, GONE)))[2] is True


async def test_denied_at_the_threads_of_a_pass(rig: OrgRig) -> None:
    """Criteria 3 and 4: the Git list is in the batch of the threads, and no file of it is
    recorded ``denied``. Its deletion is applied."""
    await rig.sync()
    rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    before = await revisions(rig)
    rig.transport.hook = denied_from(rig, "issues")
    await rig.sync()
    assert rig.model.denied == {ALPHA}
    assert await partial(rig)
    removed = {paths.file_id(ALPHA, path) for path in (GONE, b"move.md")}
    assert await revisions(rig) == {k: v for k, v in before.items() if k not in removed}
    assert await rig.live() >= others(rig)
    rig.transport.hook = None
    rig.model.denied.clear()
    await assert_back(rig, "first", "edit")


@pytest.mark.parametrize("synced", [True, False])
@pytest.mark.parametrize("part", ["issues", "pulls"])
async def test_denied_at_the_threads_of_a_reconcile(
    rig: OrgRig, tmp_path: Path, synced: bool, part: str
) -> None:
    """Criteria 3 and 4: its files were read, and none of them is written."""
    if synced:
        await rig.sync()
        assert mirror_dirs(tmp_path)
        rig.model.touch()
        rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    before = await revisions(rig)
    rig.transport.hook = denied_from(rig, part)
    await rig.reconcile()
    assert rig.model.denied == {ALPHA}
    assert await partial(rig)
    assert await revisions(rig) == before
    await assert_hidden(rig)
    assert mirror_dirs(tmp_path) == []
    assert await rig.live() >= others(rig)
    rig.transport.hook = None
    rig.model.denied.clear()
    if synced:
        await assert_back(rig, "first", "edit")
        assert (await rig.asset(paths.file_id(ALPHA, GONE)))[2] is True
        return
    await rig.sync()  # the catalog never held it: the missing mirror makes the pass list it all
    assert await rig.live(ITEM) >= shown(rig, "first")


async def test_denied_without_a_git_target(rig: OrgRig) -> None:
    """Decision 4, amended: no sync finds it, its threads do, in the batch of its own change."""
    rig.model.repos[ALPHA].default_branch = ""
    rig.model.denied.add(ALPHA)
    await rig.sync()
    assert await partial(rig)
    assert await rig.live(ITEM) == set()
    rig.model.denied.clear()
    rig.model.repos[ALPHA].default_branch = "main"
    await assert_back(rig, "first")


async def test_a_403_that_is_over_shows_nothing(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decisions 2 and 3, amended: a thread is redacted, then its repository is opened to one more
    reader. ``discover`` meets 403 and every ``permissions()`` is answered. Nobody sees the old
    text, or anything else that was not read again."""
    thread = f"{ITEM}/issue/1"
    await rig.sync()
    (old,) = await rig.revisions(thread)
    rig.model.repos[ALPHA].threads[1].title = "Redacted"
    rig.model.touch()
    rig.model.repos[ALPHA].collaborators.append(9)
    permissions = GitHubConnector.permissions

    async def answered(self: GitHubConnector, source: Source, ref: ItemRef) -> PermissionEvidence:
        rig.model.denied.clear()
        return await permissions(self, source, ref)

    with monkeypatch.context() as patch:
        patch.setattr(GitHubConnector, "permissions", answered)
        rig.model.denied.add(ALPHA)
        await rig.reconcile()
    assert rig.model.denied == set()
    assert await rig.revisions(thread) == [old]
    assert await rig.live(ITEM) == shown(rig, "first")
    await assert_hidden(rig)
    await assert_back(rig, "first")
    assert (await rig.current_revision(thread))[0] != old[0]
    assert await rig.visible(thread, user(9))


async def test_a_change_of_an_earlier_batch_stays(
    rig: OrgRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 4, accepted: a full batch ends right after the repository change, before the sync
    that finds the repository denied. The change is recorded ``denied``, which hides the item
    until its revision changes (the ``core`` follow-up of ``docs/work/M05-23.md``)."""
    await rig.sync()
    monkeypatch.setattr(changes_pass, "CHANGES_PER_BATCH", 1)
    rig.model.touch()
    rig.model.denied.add(ALPHA)
    await rig.sync()
    assert await partial(rig)
    assert (await rig.current_revision(ITEM))[1] == "denied"
    assert not await rig.visible(ITEM, team(10))
    rig.model.denied.clear()
    rig.model.touch()
    await assert_back(rig, "first")


@pytest.mark.parametrize("readable", [False, True])
async def test_every_repository_denied(rig: OrgRig, readable: bool) -> None:
    """Criterion 9: a credential that lost its access fails the run, and nothing is written."""
    await rig.sync()
    if not readable:
        rig.model.repos.pop(EPSILON)  # disabled: nothing of it is read, so nothing is denied
    before = await rig.evidence_rows(ITEM)
    live = await rig.live()
    rig.model.denied.update(number for number in rig.model.repos if number != EPSILON)
    if readable:
        await rig.reconcile()
        await assert_hidden(rig)
        assert await partial(rig)
        return
    with pytest.raises(ListingUnavailable):
        await rig.reconcile()
    assert await rig.live() == live
    assert await rig.evidence_rows(ITEM) == before
    assert await rig.visible(ITEM, team(10))
    assert (await rig.runs())[-1][:2] == ("reconcile", "failed")
