"""A Jira issue and a comment over the size limit (``docs/work/M12-118.md`` criteria 3 and 4; this
connector has no attachment items), over the real ``sync`` and ``reconcile``. Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.jira.connector import JiraConnector
from tests.connectors.over_limit import not_under_its_earlier_name, seen_when_not_renamed

from .engine_support import SiteRig
from .server import group
from .test_confirmed import restrict

pytestmark = pytest.mark.anyio

STAFF = group("staff")
ITEMS = ["20005", "comment:30005"]


def open_(rig: SiteRig, item: str) -> None:
    if item.startswith("comment:"):
        rig.model.restrict("20005", "30005", None)
    else:
        rig.model.secure("20005", None)


@pytest.mark.parametrize("item", ITEMS, ids=["issue", "comment"])
async def test_seen_when_not_renamed(rig: SiteRig, item: str) -> None:
    restrict(rig, item)
    await seen_when_not_renamed(
        rig, item, lambda: rig.visible(item, STAFF), lambda: open_(rig, item)
    )


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("item", ITEMS, ids=["issue", "comment"])
async def test_not_under_its_earlier_name(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str, item: str
) -> None:
    restrict(rig, item)
    await not_under_its_earlier_name(
        rig,
        monkeypatch,
        JiraConnector,
        handler,
        item,
        lambda: rig.visible(item, STAFF),
        lambda: open_(rig, item),
        lambda: rig.model.move("20005", "10001", "BETA-9"),
        lambda: rig.model.edit("20005"),
    )
