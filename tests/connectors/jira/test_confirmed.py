"""An issue or a comment that is cleaned and then opened between the read of its content and of
its permissions is not given to the new readers with the old content (``docs/work/M12-100.md``
criterion 3), over the real ``sync`` and ``reconcile``. Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.jira.connector import JiraConnector
from tests.connectors.opened_between import before_permissions

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio

STAFF, DEVS = group("staff"), group("devs")


def restrict(rig: SiteRig, item: str) -> None:
    if item.startswith("comment:"):
        rig.model.restrict("20005", "30005", ("group", "devs"))
    else:
        rig.model.secure("20005", "100")


def clean_and_open(rig: SiteRig, item: str) -> None:
    rig.model.edit("20005")
    if item.startswith("comment:"):
        rig.model.restrict("20005", "30005", None)
    else:
        rig.model.secure("20005", None)


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("item", ["20005", "comment:30005"], ids=["issue", "comment"])
async def test_cleaned_and_opened_between(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str, item: str
) -> None:
    restrict(rig, item)
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible(item, DEVS)
    assert not await rig.visible(item, STAFF)
    old = (await rig.current_revision(item))[0]
    if handler == "sync":
        rig.model.edit("20005")
    done = before_permissions(monkeypatch, JiraConnector, lambda: clean_and_open(rig, item))
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert done
    seen = await rig.visible(item, STAFF)
    held = (await rig.current_revision(item))[0]
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible(item, STAFF)
    new = (await rig.current_revision(item))[0]
    assert new != old
    if seen:
        assert held == new
