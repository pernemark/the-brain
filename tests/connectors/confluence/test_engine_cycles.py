"""Change-and-restore cycles through the engine (M06-3). Synthetic.

The engine skips a change whose key the asset already logged, ``permissions()`` included, and the
connector's key is ``<id>:<version>``, which a restriction, a move or a trash does not change. Those
events are observed by reconcile (M06-2 decision 7), whose keys are new on every run, so a state
that returns to an earlier one is still read again.
"""

from __future__ import annotations

import pytest

from .engine_support import SiteRig
from .server import group, user

pytestmark = pytest.mark.anyio

STAFF, DEVS, LEADS = group("staff"), group("devs"), group("leads")


async def test_restriction_added_removed_added(rig: SiteRig) -> None:
    await rig.sync()
    for _ in range(2):
        rig.model.restrict("1002", groups=["devs"])
        await rig.sync()
        await rig.reconcile()
        assert not await rig.visible("1003", STAFF)
        rig.model.restrict("1002", users=["u-eve"], groups=["devs"])
        await rig.reconcile()
        assert await rig.visible("1003", user("u-eve"))
        rig.model.unrestrict("1002")
        await rig.sync()
        await rig.reconcile()
        assert await rig.visible("1003", STAFF)
    assert (await rig.runs())[-2][2]["replayed"] > 0  # the sync skipped the unchanged keys


async def test_moved_and_moved_back(rig: SiteRig) -> None:
    rig.reads.groups["BETA"] = ["leads"]
    await rig.sync()
    await rig.reconcile()
    for space, seen, hidden in (("BETA", LEADS, STAFF), ("ALPHA", STAFF, None)) * 2:
        rig.model.move("1005", space=space)
        await rig.sync()
        await rig.reconcile()
        assert await rig.collection_of("1005") == space
        assert (await rig.asset("1005"))[1].startswith(space + "/")
        assert await rig.visible("1005", seen)
        if hidden is not None:
            assert not await rig.visible("1005", hidden)


async def test_trashed_restored_and_trashed_again(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    for _ in range(2):
        rig.model.trash("1005")
        await rig.reconcile()
        assert (await rig.asset("1005"))[2] is True
        rig.model.trash("1005", trashed=False)
        rig.model.restrict("1005", groups=["devs"])  # restored under another restriction
        await rig.sync()  # the same key: nothing happens until reconcile
        await rig.reconcile()
        assert (await rig.asset("1005"))[2] is False
        assert await rig.visible("1005", DEVS)
        assert not await rig.visible("1005", STAFF)
        rig.model.unrestrict("1005")
