"""An older text of an issue is read only by those who could read it (M10-17 criteria 1 and 3),
through the real sync and reconcile, over HTTP and MCP. Synthetic."""

from __future__ import annotations

import pytest

from tests.mcp.older_support import extract, readers

from .engine_support import SiteRig
from .model import LEVEL
from .server import group

pytestmark = pytest.mark.anyio

STAFF, DEVS = group("staff"), group("devs")
ISSUE = "20005"
WAS, NOW = "medlar", "quince"


async def before_the_change(rig: SiteRig) -> str:
    """The issue under the security level of ``devs``; the name of its revision."""
    ticket = rig.model.issues[ISSUE]
    ticket.level, ticket.description = LEVEL, f"The cellar keeps the {WAS}."
    await rig.sync()
    await rig.reconcile()
    await extract(rig)
    assert STAFF not in (await rig.current_evidence(ISSUE))[1]
    return (await rig.current_revision(ISSUE))[0]


async def test_an_issue_that_was_cleaned_and_opened(rig: SiteRig) -> None:
    older = await before_the_change(rig)
    rig.model.issues[ISSUE].description = f"The cellar keeps the {NOW}."
    rig.model.edit(ISSUE)
    await rig.sync()
    rig.model.secure(ISSUE, None)
    await rig.sync()
    await rig.reconcile()
    async with readers(rig, [DEVS], [STAFF]) as seen:
        await seen.only_for_before(ISSUE, older, WAS, NOW)


async def test_an_issue_that_was_deleted_restored_cleaned_and_opened(rig: SiteRig) -> None:
    """Criterion 3: what is recorded while the item is deleted here names no revision."""
    older = await before_the_change(rig)
    ticket = rig.model.issues[ISSUE]
    rig.model.delete(ISSUE)
    await rig.reconcile()
    assert (await rig.asset(ISSUE))[2] is True
    del rig.model.deleted[ISSUE]
    rig.model.issues[ISSUE] = ticket
    ticket.description = f"The cellar keeps the {NOW}."
    rig.model.secure(ISSUE, None)
    await rig.sync()
    assert (await rig.changes(ISSUE))[-1][0] == "ignored"
    assert (await rig.asset(ISSUE))[2] is True
    assert await rig.current_revision(ISSUE) == (older, "fetched")
    assert STAFF in (await rig.current_evidence(ISSUE))[1]
    await rig.reconcile()
    assert (await rig.asset(ISSUE))[2] is False
    async with readers(rig, [DEVS], [STAFF]) as seen:
        await seen.only_for_before(ISSUE, older, WAS, NOW)
