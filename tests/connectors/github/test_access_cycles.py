"""M05-18 criteria 2 to 5 through the engine's sync and reconcile, on real PostgreSQL: the
repository's visibility changes around one connector call, with its timestamps unmoved. Visibility
of the item is decided only through ``brain.permissions``. Synthetic data only."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256

import pytest

from brain.connectors.github import GitHubConnector
from brain.core.connector_api import FetchedItem, ItemRef, PermissionEvidence, Source
from tests.connectors.github import test_repository_cycles as cycles
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team, user
from tests.connectors.github.org_engine_support import OrgRig
from tests.connectors.github.org_fake import ALPHA

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
EVIDENCE = {"private": cycles.PRIVATE, "public": ["public"]}
Around = dict[tuple[str, str], Callable[[], None]]
engine_url, rig = cycles.engine_url, cycles.rig  # fixtures


@pytest.fixture
def around(monkeypatch: pytest.MonkeyPatch) -> Around:
    """What to do ``before`` and ``after`` the item's next ``fetch`` or ``permissions`` call."""
    steps: Around = {}
    fetch, permissions = GitHubConnector.fetch, GitHubConnector.permissions

    def step(when: str, method: str, ref: ItemRef) -> None:
        if ref.external_id == ITEM and (when, method) in steps:
            steps.pop((when, method))()

    async def fetched(self: GitHubConnector, source: Source, ref: ItemRef) -> FetchedItem:
        step("before", "fetch", ref)
        try:
            return await fetch(self, source, ref)
        finally:
            step("after", "fetch", ref)

    async def read(self: GitHubConnector, source: Source, ref: ItemRef) -> PermissionEvidence:
        step("before", "permissions", ref)
        try:
            return await permissions(self, source, ref)
        finally:
            step("after", "permissions", ref)

    monkeypatch.setattr(GitHubConnector, "fetch", fetched)
    monkeypatch.setattr(GitHubConnector, "permissions", read)
    return steps


def turn(rig: OrgRig, visibility: str) -> Callable[[], None]:
    def change() -> None:
        rig.model.repos[ALPHA].visibility = visibility

    return change


def view_hash(visibility: str) -> str:
    text = (
        f"Repository: synthetic-org/alpha\nDefault branch: main\nVisibility: {visibility}\n"
        f"Archived: no\n\nSynthetic repository {ALPHA}"
    )
    return sha256(text.encode()).hexdigest()


async def content(rig: OrgRig) -> str | None:
    """The hash of the item's current content."""
    found: str | None = await rig.one(
        "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ITEM,
    )
    return found


async def stored(rig: OrgRig) -> set[str]:
    """Every content hash in the catalog."""
    return {row[0] for row in await rig.rows("SELECT content_hash FROM content_objects")}


async def hidden(rig: OrgRig) -> bool:
    """No subject sees the item: neither one without a grant nor a granted one."""
    seen = [
        await rig.visible(ITEM),
        await rig.visible(ITEM, user(99), team(99)),
        await rig.visible(ITEM, team(10)),
        await rig.visible(ITEM, user(7)),
    ]
    return not any(seen)


async def assert_private(rig: OrgRig) -> None:
    status, principals = await rig.current_evidence(ITEM)
    assert (status, sorted(principals)) == ("known", cycles.PRIVATE)
    assert await rig.visible(ITEM, team(10))
    assert not await rig.visible(ITEM)
    assert not await rig.visible(ITEM, user(99), team(99))


# --- criterion 2 -----------------------------------------------------------------------------


@pytest.mark.parametrize("job", ["sync", "reconcile"])
async def test_public_only_while_permissions_reads(rig: OrgRig, around: Around, job: str) -> None:
    if job == "reconcile":
        await rig.sync()
        await assert_private(rig)
    around["before", "permissions"] = turn(rig, "public")
    around["after", "permissions"] = turn(rig, "private")
    await (rig.sync() if job == "sync" else rig.reconcile())
    assert not around
    assert not await rig.visible(ITEM)
    assert not await rig.visible(ITEM, user(99), team(99))
    assert (await rig.current_evidence(ITEM))[0] == "unknown"

    await rig.sync()
    assert await hidden(rig)

    await rig.reconcile()
    await assert_private(rig)
    assert await content(rig) == view_hash("private")


# --- criterion 3 -----------------------------------------------------------------------------


@pytest.mark.parametrize("synced", [False, True], ids=["new", "synced"])
@pytest.mark.parametrize("method", ["fetch", "permissions"])
@pytest.mark.parametrize(("old", "new"), [("private", "public"), ("public", "private")])
async def test_one_change(
    rig: OrgRig, around: Around, old: str, new: str, method: str, synced: bool
) -> None:
    turn(rig, old)()
    if synced:
        await rig.sync()
        rig.model.touch()  # so that the next pass reads the item
    around["before", method] = turn(rig, new)
    await rig.sync()
    assert not around
    assert await hidden(rig)
    assert (await rig.current_evidence(ITEM))[0] == "unknown"
    assert await content(rig) != view_hash(new)

    await rig.sync()
    assert (await rig.asset(ITEM))[2] is False
    assert (await rig.current_revision(ITEM))[1] == "fetched"
    assert await content(rig) == view_hash(new)
    status, principals = await rig.current_evidence(ITEM)
    assert (status, sorted(principals)) == ("known", EVIDENCE[new])
    assert await rig.visible(ITEM, team(10))
    assert await rig.visible(ITEM) is (new == "public")


# --- criterion 4 -----------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["fetch", "permissions"])
async def test_ordinary_edit(rig: OrgRig, around: Around, method: str) -> None:
    around["before", method] = rig.model.touch
    await rig.sync()
    assert not around
    assert (await rig.current_revision(ITEM))[1] == "fetched"
    assert await content(rig) == view_hash("private")
    await assert_private(rig)

    await rig.sync()
    await assert_private(rig)


# --- criterion 5 -----------------------------------------------------------------------------


async def test_public_only_while_fetch_reads(rig: OrgRig, around: Around) -> None:
    around["before", "fetch"] = turn(rig, "public")
    around["after", "fetch"] = turn(rig, "private")
    await rig.sync()
    assert not around
    assert view_hash("public") not in await stored(rig)
    assert (await rig.current_revision(ITEM))[1] == "failed"
    status, principals = await rig.current_evidence(ITEM)
    assert (status, sorted(principals)) == ("known", cycles.PRIVATE)
    assert not await rig.visible(ITEM)

    await rig.reconcile()
    await assert_private(rig)
    assert await content(rig) == view_hash("private")
    assert view_hash("public") not in await stored(rig)
