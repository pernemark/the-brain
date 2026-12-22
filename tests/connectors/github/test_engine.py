"""GitHub through the real sync and reconcile on PostgreSQL (M05-6 criteria 5 and 6): the M05
"done when" on synthetic fixtures. Visibility is decided only through ``brain.permissions``."""

from __future__ import annotations

import asyncio
import hashlib
import random
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from brain.core.connector_api import ConnectorError
from brain.testing import services
from brain.testing.fake_git import add_commits
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import (
    FIRST_FILES,
    GONE,
    README,
    World,
    _initial_items,
    alpha_file,
    team,
    user,
)
from tests.connectors.github.org_engine_support import MAX_MIRROR_BYTES, OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, EPSILON, GAMMA, ORG
from tests.connectors.github.org_git import EDITED, FIRST

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ALPHA_PREFIX = f"repo/{ALPHA}"
WEB = "https://github.com/synthetic-org/alpha"


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch) as made:
        made.remotes.push(ALPHA, made.remotes.alpha["first"])
        yield made


def _blob(content: object) -> str:
    assert isinstance(content, bytes)
    data = b"blob %d\x00" % len(content) + content
    return "git:" + hashlib.sha1(data, usedforsecurity=False).hexdigest()


async def _totals(rig: OrgRig) -> list[int]:
    found = []
    for table in ("assets", "asset_revisions", "asset_changes"):
        found.append(await rig.one(f"SELECT count(*) FROM {table}"))
    return found


async def _link(rig: OrgRig, ext: str) -> str:
    found = await rig.one(
        "SELECT canonical_url FROM assets WHERE source_id = %s AND external_id = %s",
        rig.source_id,
        ext,
    )
    return str(found)


async def test_backfill_and_restart(rig: OrgRig) -> None:
    """D8: a second sync, and one restarted after a batch cancelled mid-pass, add nothing
    twice. File revisions are blob ids and links name the commit."""
    stuck = asyncio.Event()

    async def hook(url: str) -> None:
        if "/repositories/1004/pulls" in url:
            stuck.set()
            await asyncio.Event().wait()

    expected = set(_initial_items(World(rig.model, rig.remotes)))
    rig.transport.hook = hook
    task = asyncio.create_task(rig.sync())
    await asyncio.wait_for(stuck.wait(), 60)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert 0 < len(await rig.live()) < len(expected)
    rig.transport.hook = None
    await rig.sync()
    assert await rig.live() == expected
    for ext in expected:
        assert (await rig.asset(ext))[3] is not None, ext  # a current revision
    totals = await _totals(rig)
    assert totals[0] == totals[1] == totals[2] == len(expected)
    await rig.sync()
    assert await _totals(rig) == totals
    head = rig.remotes.alpha["first"]
    assert await rig.current_revision(README) == (_blob(FIRST[b"README.md"]), "fetched")
    assert await _link(rig, README) == f"{WEB}/blob/{head}/README.md"
    for ext in FIRST_FILES:
        assert f"/blob/{head}/" in await _link(rig, ext), ext
    assert await _link(rig, f"{ALPHA_PREFIX}/commit/{head}") == f"{WEB}/commit/{head}"


async def test_versions_renames_deletions(rig: OrgRig) -> None:
    await rig.sync()
    rig.model.touch()
    rig.remotes.push(ALPHA, rig.remotes.alpha["edit"])
    await rig.sync()
    assert [r[0] for r in await rig.revisions(README)] == [
        _blob(FIRST[b"README.md"]),
        _blob(EDITED[b"README.md"]),
    ]
    assert (await rig.current_revision(README))[0] == _blob(EDITED[b"README.md"])
    head = rig.remotes.alpha["edit"]
    assert await _link(rig, README) == f"{WEB}/blob/{head}/README.md"
    for gone in (GONE, alpha_file("move.md")):
        assert (await rig.asset(gone))[2] is True, gone
    moved = await rig.asset(alpha_file("moved.md"))
    assert moved[2] is False
    assert moved[0] != (await rig.asset(alpha_file("move.md")))[0]


async def test_unavailable_is_labelled(rig: OrgRig) -> None:
    """D9: a disabled repository and a mirror over its bound are ``skipped`` with a reason."""
    await rig.sync()
    await rig.reconcile()
    files = f"repo/{GAMMA}/file/"
    assert await rig.live(files)
    huge = random.Random(1).randbytes(3 * MAX_MIRROR_BYTES)
    await add_commits(rig.remotes.paths[GAMMA], [{b"huge.bin": huge}])
    rig.model.touch()
    await rig.reconcile()
    found = await rig.rows(
        "SELECT a.external_id, i.state, i.reason FROM coverage_items i "
        "JOIN assets a ON a.id = i.asset_id WHERE a.source_id = %s "
        "AND a.external_id LIKE 'repo/%%/tree' ORDER BY a.external_id",
        rig.source_id,
    )
    assert found == [
        (f"repo/{GAMMA}/tree", "skipped", "too_large"),
        (f"repo/{EPSILON}/tree", "skipped", "disabled"),
    ]
    assert not await rig.live(files)
    assert not await rig.live(f"repo/{EPSILON}/file/")


async def test_revocation_after_reconcile(rig: OrgRig) -> None:
    """D13: invisible in the reconcile that observed the removed team."""
    await rig.sync()
    await rig.reconcile()
    items = await rig.live(ALPHA_PREFIX)
    forms = {ext.split("/")[2] for ext in items if ext.count("/") > 1}
    assert {"file", "commit", "issue", "pull"} <= forms
    for ext in items:
        if "file-sha256" not in ext:  # skipped: never read, so never visible
            assert await rig.visible(ext, team(10)), ext
            assert await rig.visible(ext, team(11)), ext
    rig.model.repos[ALPHA].teams = []
    await rig.reconcile()
    for ext in items:
        assert not await rig.visible(ext, team(10), team(11)), ext
    assert await rig.visible(README, user(7))


async def test_unknown_hides(rig: OrgRig) -> None:
    await rig.sync()
    await rig.reconcile()
    items = await rig.live(ALPHA_PREFIX)
    assert await rig.visible(README, team(10))
    rig.model.teams_404.add(ALPHA)
    await rig.reconcile()
    for ext in items:
        assert not await rig.visible(ext, team(10), user(7)), ext
        assert not await rig.visible(ext), ext  # nothing is public


async def test_repository_removed(rig: OrgRig) -> None:
    await rig.sync()
    await rig.reconcile()
    items = await rig.live(ALPHA_PREFIX)
    del rig.model.repos[ALPHA]
    await rig.reconcile()
    assert not await rig.live(ALPHA_PREFIX)
    for ext in items:
        assert (await rig.asset(ext))[2] is True, ext
        assert not await rig.visible(ext, team(10), user(7)), ext


async def test_inventory_failure_deletes_nothing(rig: OrgRig) -> None:
    await rig.sync()
    await rig.reconcile()
    before = await rig.live()
    rig.model.broken_listing = ORG
    with pytest.raises(ConnectorError):
        await rig.reconcile()
    assert (await rig.runs())[-1][:2] == ("reconcile", "failed")
    assert await rig.live() == before
