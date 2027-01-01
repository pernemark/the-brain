"""A Confluence Cloud attachment over the size limit (``docs/work/M12-118.md`` criteria 3 and 4),
over the real ``sync`` and ``reconcile``. Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.confluencecloud.connector import ConfluenceCloudConnector
from tests.connectors.over_limit import not_under_its_earlier_name, seen_when_not_renamed

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio
ITEM = "att30"
READER = (group("staff"),)  # of the space; not of ``leads``, who alone have page 10 at first


def restrict(rig: SiteRig, *readers: str) -> None:
    node = rig.cloud.model.nodes["10"]
    node.state = "VIEW_RESTRICTED" if readers else "OPEN"
    node.readers = [("group", name) for name in readers]


def rename(rig: SiteRig) -> None:
    attachment = rig.cloud.model.attachments[ITEM]
    attachment.title = "renamed.txt"
    attachment.version += 1


def edit(rig: SiteRig) -> None:
    rig.cloud.model.attachments[ITEM].version += 1


async def test_seen_when_not_renamed(rig: SiteRig) -> None:
    restrict(rig, "leads")
    await seen_when_not_renamed(
        rig, ITEM, lambda: rig.visible(ITEM, *READER), lambda: restrict(rig)
    )


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_not_under_its_earlier_name(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    restrict(rig, "leads")
    await not_under_its_earlier_name(
        rig,
        monkeypatch,
        ConfluenceCloudConnector,
        handler,
        ITEM,
        lambda: rig.visible(ITEM, *READER),
        lambda: restrict(rig),
        lambda: rename(rig),
        lambda: edit(rig),
    )
