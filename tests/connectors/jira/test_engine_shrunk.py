"""A sync goes on when issues left the search between two batches (M06-25 criterion 1): the real
sync handler on PostgreSQL over the stateful site. Synthetic."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from brain.connectors.jira.checkpoint_policy import OVERLAP
from brain.connectors.jira.items_policy import jql_date

from .engine_support import SiteRig

pytestmark = pytest.mark.anyio


async def _state(rig: SiteRig) -> dict[str, object]:
    value = await rig.checkpoint()
    assert value is not None
    state: dict[str, object] = json.loads(value)
    return state


async def test_a_sync_goes_on_after_issues_left_the_search(rig: SiteRig) -> None:
    for number in range(109):  # 120 issues with the small site's 11: three search pages
        ident = str(40000 + number)
        rig.model.add(ident, "10001", f"BETA-{100 + number}", (str(50000 + number),))
    in_order = sorted(
        (i for i, t in rig.model.issues.items() if t.project != "10002"),
        key=lambda i: (rig.model.issues[i].updated, rig.model.issues[i].key),
    )
    assert len(in_order) == 120

    rig.transport.fail["startAt=100"] = 500
    with pytest.raises(Exception, match=r"."):
        await rig.sync()
    stuck = await _state(rig)
    assert (stuck["since"], stuck["start"]) == (None, 100)

    # One issue of the first batches stays, and the 20 that no batch had read.
    kept = [in_order[0], *in_order[100:]]
    assert len(kept) == 21
    for ident in in_order[1:100]:
        rig.model.delete(ident)
    rig.transport.fail.clear()
    await rig.sync()

    assert (await rig.runs())[-1][1] == "succeeded"
    wanted = set(kept)
    for ident in kept:
        wanted |= {f"comment:{note}" for note in rig.model.issues[ident].comments}
    assert len(wanted) > 21 + 19
    found = await rig.rows(
        "SELECT external_id FROM assets WHERE source_id = %s AND current_revision_id IS NOT NULL",
        rig.source_id,
    )
    assert wanted <= {row[0] for row in found}
    # Read again is not stored again (criterion 5).
    doubled = await rig.rows(
        "SELECT a.external_id FROM assets a JOIN asset_revisions r ON r.asset_id = a.id "
        "WHERE a.source_id = %s GROUP BY a.id HAVING count(*) > 1",
        rig.source_id,
    )
    assert doubled == []
    assert (await rig.asset(in_order[0]))[2] is False

    done = await _state(rig)
    began = datetime.fromisoformat(str(stuck["pass_start"]))
    assert (done["since"], done["start"]) == (jql_date(began - OVERLAP), 0)
    assert done["pass_start"] != stuck["pass_start"]

    rig.model.edit(in_order[-1])
    before = await rig.current_revision(in_order[-1])
    await rig.sync()
    assert await rig.current_revision(in_order[-1]) != before
