"""A page or an attachment that is cleaned and then opened between the read of its content and of
its permissions is not given to the new readers with the old content (``docs/work/M12-100.md``
criterion 3), over the real ``sync`` and ``reconcile``. Synthetic."""

from __future__ import annotations

import pytest

from brain.connectors.confluence.connector import ConfluenceConnector
from tests.connectors.opened_between import before_permissions

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio

STAFF, DEVS = group("staff"), group("devs")


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("item", ["1003", "att2001"], ids=["page", "attachment"])
async def test_cleaned_and_opened_between(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str, item: str
) -> None:
    rig.model.restrict("1003", groups=["devs"])
    await rig.sync()
    assert not await rig.visible(item, STAFF)
    if handler == "sync":
        rig.model.edit(item)

    def clean_and_open() -> None:
        rig.model.edit(item)
        rig.model.unrestrict("1003")

    old = (await rig.current_revision(item))[0]
    done = before_permissions(monkeypatch, ConfluenceConnector, clean_and_open)
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert done
    new = str(rig.model.nodes[item].version)
    assert await rig.visible(item, DEVS)
    if await rig.visible(item, STAFF):
        assert (await rig.current_revision(item))[0] == new != old
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible(item, STAFF)
    assert (await rig.current_revision(item))[0] == new
