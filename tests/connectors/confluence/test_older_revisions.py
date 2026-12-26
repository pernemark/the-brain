"""An older version of a page is read only by those who could read it (M10-17 criteria 1 and 3),
through the real sync and reconcile, over HTTP and MCP. Synthetic."""

from __future__ import annotations

import pytest

from tests.mcp.older_support import extract, readers

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio

STAFF, DEVS = group("staff"), group("devs")
PAGE = "1005"
WAS, NOW = "medlar", "quince"


def written(rig: SiteRig, word: str) -> None:
    rig.model.bodies[PAGE] = f"<p>The cellar keeps the {word}.</p>"


async def before_the_change(rig: SiteRig) -> None:
    """The page as the group ``devs`` alone could read it, version 1."""
    written(rig, WAS)
    rig.model.restrict(PAGE, groups=["devs"])
    await rig.sync()
    await rig.reconcile()
    await extract(rig)
    assert await rig.current_revision(PAGE) == ("1", "fetched")


async def test_a_page_that_was_cleaned_and_opened(rig: SiteRig) -> None:
    await before_the_change(rig)
    written(rig, NOW)
    rig.model.edit(PAGE)
    await rig.sync()
    rig.model.unrestrict(PAGE)
    await rig.sync()
    await rig.reconcile()
    assert await rig.current_revision(PAGE) == ("2", "fetched")
    async with readers(rig, [DEVS], [STAFF]) as seen:
        await seen.only_for_before(PAGE, "1", WAS, NOW)


async def test_a_page_that_was_deleted_restored_cleaned_and_opened(rig: SiteRig) -> None:
    """Criterion 3: what is recorded while the item is deleted here names no revision. The sync
    after the restoration changes nothing (``ignored``), and records the permissions."""
    await before_the_change(rig)
    rig.model.trash(PAGE)
    await rig.reconcile()
    assert (await rig.asset(PAGE))[2] is True
    rig.model.trash(PAGE, trashed=False)
    written(rig, NOW)
    rig.model.edit(PAGE)
    rig.model.unrestrict(PAGE)
    await rig.sync()
    assert (await rig.changes(PAGE))[-1][0] == "ignored"
    assert (await rig.asset(PAGE))[2] is True
    assert await rig.current_revision(PAGE) == ("1", "fetched")
    assert STAFF in (await rig.current_evidence(PAGE))[1]
    await rig.reconcile()
    assert (await rig.asset(PAGE))[2] is False
    assert await rig.current_revision(PAGE) == ("2", "fetched")
    async with readers(rig, [DEVS], [STAFF]) as seen:
        await seen.only_for_before(PAGE, "1", WAS, NOW)
