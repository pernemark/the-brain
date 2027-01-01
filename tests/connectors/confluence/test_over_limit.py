"""A Confluence attachment over the size limit (``docs/work/M12-118.md`` criteria 3 and 4), over
the real ``sync`` and ``reconcile``. Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.confluence.connector import ConfluenceConnector
from tests.connectors.over_limit import not_under_its_earlier_name, seen_when_not_renamed

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio

ITEM, STAFF = "att2001", group("staff")


async def test_seen_when_not_renamed(rig: SiteRig) -> None:
    rig.model.restrict("1003", groups=["devs"])
    await seen_when_not_renamed(
        rig, ITEM, lambda: rig.visible(ITEM, STAFF), lambda: rig.model.unrestrict("1003")
    )


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_not_under_its_earlier_name(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    rig.model.restrict("1003", groups=["devs"])

    def rename() -> None:
        rig.model.nodes[ITEM].title = "renamed.txt"
        rig.model.edit(ITEM)

    await not_under_its_earlier_name(
        rig,
        monkeypatch,
        ConfluenceConnector,
        handler,
        ITEM,
        lambda: rig.visible(ITEM, STAFF),
        lambda: rig.model.unrestrict("1003"),
        rename,
        lambda: rig.model.edit(ITEM),
    )
