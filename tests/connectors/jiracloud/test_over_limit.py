"""A Jira Cloud issue and a comment over the size limit (``docs/work/M12-118.md`` criteria 3 and 4;
this connector has no attachment items), over the real ``sync`` and ``reconcile``. Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.jiracloud.connector import JiraCloudConnector
from tests.connectors.over_limit import not_under_its_earlier_name, seen_when_not_renamed

from .engine_support import SiteRig
from .site import G

pytestmark = pytest.mark.anyio

STAFF = G("g-staff")
ITEMS = {"issue": "20004", "comment": "comment:30004"}  # under the level of ``g-devs`` at first
LATER = "2026-03-01T10:00:00.000+0000"


def open_(rig: SiteRig) -> None:
    rig.model.issues["20004"].level = None
    rig.model.issues["20004"].updated = LATER


def rename(rig: SiteRig) -> None:
    rig.model.issues["20004"].key = "ALPHA-40"
    rig.model.issues["20004"].updated = LATER


def touch(rig: SiteRig) -> None:
    rig.model.issues["20004"].updated = "2026-02-15T10:00:00.000+0000"
    rig.model.issues["20004"].comments["30004"].updated = "2026-02-15T10:00:00.000+0000"


@pytest.mark.parametrize("item", ITEMS.values(), ids=ITEMS.keys())
async def test_seen_when_not_renamed(rig: SiteRig, item: str) -> None:
    await seen_when_not_renamed(
        rig, item, lambda: rig.visible(item, STAFF), lambda: open_(rig), limit=3
    )


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("item", ITEMS.values(), ids=ITEMS.keys())
async def test_not_under_its_earlier_name(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str, item: str
) -> None:
    await not_under_its_earlier_name(
        rig,
        monkeypatch,
        JiraCloudConnector,
        handler,
        item,
        lambda: rig.visible(item, STAFF),
        lambda: open_(rig),
        lambda: rename(rig),
        lambda: touch(rig),
    )
