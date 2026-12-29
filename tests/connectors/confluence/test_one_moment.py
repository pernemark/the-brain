"""Rights of a Confluence page that were never true at one moment let nobody in
(``docs/work/M12-104.md`` criterion 2), over the real ``sync`` and ``reconcile``. Synthetic.

The connector reads the page, the view restriction of each node from the root, then the space's
permission. In each scene one level is closed after it was read and another is opened before it is
read; ``staff`` never has the item.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from brain.core.connector_api import Source

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio

STAFF, DEVS = group("staff"), group("devs")


@dataclass
class Scene:
    item: str
    before: Callable[[SiteRig], None]
    changes: Callable[[SiteRig], None]
    at: str  # the request, or the grants of the space, before which the changes are made


def restricted_page(rig: SiteRig) -> None:
    rig.reads.groups["ALPHA"] = ["devs"]


def restrict_then_open_space(rig: SiteRig) -> None:
    rig.model.restrict("1005", groups=["devs"])
    rig.reads.groups["ALPHA"] = ["devs", "staff"]


def restricted_leaf(rig: SiteRig) -> None:
    rig.model.restrict("1003", groups=["devs"])


def restrict_ancestor_then_lift(rig: SiteRig) -> None:
    rig.model.restrict("1001", groups=["devs"])
    rig.model.unrestrict("1003")


def two_restricted(rig: SiteRig) -> None:
    rig.model.restrict("1005", groups=["devs"])
    rig.model.restrict("1006", groups=["devs"])


def move_below_then_lift(rig: SiteRig) -> None:
    rig.model.move("1005", parent="1006")
    rig.model.unrestrict("1005")


SCENES = {
    "restricted, then the space opened": Scene(
        "1005", restricted_page, restrict_then_open_space, "grants"
    ),
    "an ancestor restricted, then the restriction lifted": Scene(
        "1003", restricted_leaf, restrict_ancestor_then_lift, "content/1003/restriction"
    ),
    "moved below a restricted page, then its own lifted": Scene(
        "1005", two_restricted, move_below_then_lift, "content/1005/restriction"
    ),
}


def make_the_changes_within_one_read(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, scene: Scene
) -> list[bool]:
    done: list[bool] = []
    reading: list[str] = []

    def act() -> None:
        done.append(True)
        scene.changes(rig)

    async def request(url: str) -> None:
        if "/restriction/" in url:
            reading.append(url)
        if not done and scene.at in url:
            act()

    real = rig.reads.space_grants

    async def space_grants(client: Any, source: Source, key: str) -> Any:
        if not done and scene.at == "grants" and reading and scene.item in reading[-1]:
            act()
        return await real(client, source, key)

    rig.transport.hook = request
    monkeypatch.setattr(rig.reads, "space_grants", space_grants)
    return done


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("name", SCENES)
async def test_nobody_is_let_in(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str, name: str
) -> None:
    scene = SCENES[name]
    scene.before(rig)
    await rig.sync()
    assert await rig.visible(scene.item, DEVS)
    assert not await rig.visible(scene.item, STAFF)
    if handler == "sync":
        rig.model.edit(scene.item)
    done = make_the_changes_within_one_read(rig, monkeypatch, scene)
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert done
    assert not await rig.visible(scene.item, STAFF)
    await rig.reconcile()
    assert not await rig.visible(scene.item, STAFF)
    assert await rig.visible(scene.item, DEVS)
