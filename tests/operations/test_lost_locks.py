"""What a purge and a sync still write after the database session of their lock has ended (M12-63,
``docs/developer-commands.md``, "Locks that guard a write outside PostgreSQL"). Real PostgreSQL,
S3, OpenSearch, Git mirrors and spool; synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.core import content_purge
from brain.core.connector_errors import KnownItemsUnavailable
from brain.core.git_mirror import MirrorStore
from brain.operations import purge as command
from brain.operations import purge_run
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import team
from tests.connectors.github.org_engine_support import OrgRig, org_rig
from tests.connectors.github.org_fake import ALPHA, ZETA
from tests.core.lost_lock_support import CHECKPOINT_ROW, Gate, advisory, lost_lock
from tests.operations.purge_support import PurgeWorld, expire, purge_world
from tests.operations.test_purge import A_ONE, B_ONE, cut, filled
from tests.operations.test_purge_mirrors import ITEM, away, mirrored, purge

pytestmark = pytest.mark.anyio


# --- the run lock of the purge -------------------------------------------------------------------


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


STEPS: dict[str, tuple[Any, str]] = {
    "items": (purge_run.Purge, "_items"),
    "code": (purge_run.code_purge, "purge_code"),  # type: ignore[attr-defined]
    "mirrors": (purge_run.Purge, "_mirrors"),
    "records": (purge_run.extraction_purge, "purge_records"),  # type: ignore[attr-defined]
    "blobs": (content_purge, "purge_blobs"),
}


@pytest.mark.parametrize("step", STEPS)
async def test_two_purges_at_once_purge_what_one_does(
    world: PurgeWorld, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first does the rest of its steps after the second has done all of its own.
    Mutation: ``Purge.record`` on a connection of its own, so that the first replaces the
    record of the second."""
    await filled(world, canary=A_ONE)
    await cut(world, "deleted", A_ONE)
    await world.expire()
    owner, name = STEPS[step]
    gate = Gate()
    monkeypatch.setattr(owner, name, gate.before(getattr(owner, name)))
    run_lock = advisory(command.RUN_LOCK)
    async with lost_lock(world.url, run_lock, world.purge(), gate) as first:
        await world.clean()
        after = await world.everything()
        record = await world.rows("SELECT * FROM purge_record")
    assert [(p.step, p.source_id) for p in first.result().problems] == [("record", None)]
    assert await world.traces() == []
    assert await world.documents_of(B_ONE)
    assert await world.everything() == after
    assert await world.rows("SELECT * FROM purge_record") == record
    assert not any((await world.clean()).totals.values())  # and the lock is free


# --- the checkpoint row, and the mirrors ---------------------------------------------------------


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(
    engine_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git: None,  # noqa: F811
) -> AsyncIterator[OrgRig]:
    async with org_rig(engine_url, tmp_path, monkeypatch, only=[ALPHA, ZETA]) as made:
        made.remotes.push(ALPHA, made.remotes.alpha["first"])
        yield made


async def test_a_late_removal_takes_a_mirror_until_the_next_sync(
    rig: OrgRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The purge has seen that the repository is gone; it returns before the mirror is removed.
    Mutation: ``git_items.synced_heads`` passes over a known repository without a mirror."""
    await rig.sync()
    items = await rig.live(ITEM)
    alpha = await away(rig)
    remove = Gate()
    monkeypatch.setattr(MirrorStore, "remove", remove.before(MirrorStore.remove))
    async with lost_lock(rig.url, CHECKPOINT_ROW, purge(rig, tmp_path), remove) as first:
        rig.model.repos[ALPHA] = alpha
        await rig.sync()
        assert await rig.live(ITEM) == items
        assert mirrored(tmp_path, rig) == {f"r{ALPHA}", f"r{ZETA}"}
    assert {problem.step for problem in first.result().problems} == {"mirrors"}
    assert mirrored(tmp_path, rig) == {f"r{ZETA}"}
    assert await rig.live(ITEM) == items
    for item in items:
        assert await rig.visible(item, team(10)), item
        assert not await rig.visible(item), item
    await rig.sync()
    assert mirrored(tmp_path, rig) == {f"r{ALPHA}", f"r{ZETA}"}
    assert await rig.live(ITEM) == items
    assert (await purge(rig, tmp_path)).totals["mirrors"] == 0


async def test_a_late_sync_brings_a_mirror_back_until_the_next_purge(
    rig: OrgRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source is removed and purged while the sync is about to fetch.
    Mutation: ``Purge._mirrors`` only for a source of which the run purged an item."""
    await rig.sync()
    fetch = Gate()
    monkeypatch.setattr(MirrorStore, "sync", fetch.before(MirrorStore.sync))
    async with lost_lock(rig.url, CHECKPOINT_ROW, rig.sync(), fetch) as first:
        gone = "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s"
        await rig.rows(gone, rig.source_id)
        await expire(rig.url)
        done = await purge(rig, tmp_path)
        assert (done.problems, done.totals["mirrors"]) == ([], 2)
        assert mirrored(tmp_path, rig) == set()
    assert isinstance(first.exception(), KnownItemsUnavailable)  # its next read on that session
    assert mirrored(tmp_path, rig)  # back, and no item names it
    assert await rig.live() == set()
    done = await purge(rig, tmp_path)
    assert done.problems == []
    assert done.totals["mirrors"] > 0
    assert mirrored(tmp_path, rig) == set()
