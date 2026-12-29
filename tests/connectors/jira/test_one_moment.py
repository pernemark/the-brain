"""Rights of a Jira issue and comment that were never true at one moment let nobody in
(``docs/work/M12-104.md`` criterion 2), over the real ``sync`` and ``reconcile``. Synthetic.

The connector reads the issue with its security level, the project's grants, the comment with its
visibility, then the actors of the roles. In each scene one of these is closed after it was read
and another is opened before it is read; ``staff`` never has the item.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from brain.connectors.jira.connector import JiraConnector
from brain.core.connector_api import ItemRef, Source

from .engine_support import SiteRig
from .server import group

pytestmark = pytest.mark.anyio

STAFF, DEVS = group("staff"), group("devs")
ALPHA, ISSUE, COMMENT = "10000", "20005", "comment:30005"


@dataclass
class Scene:
    item: str
    before: Callable[[SiteRig], None]
    changes: Callable[[SiteRig], None]
    at: str  # the request of the item's read before which the changes are made


def devs_alone(rig: SiteRig) -> None:
    rig.model.projects[ALPHA].groups = ["devs"]


# The changes set the rights alone: the content stays, so the question of M12-100 says yes.


def secure_then_open_project(rig: SiteRig) -> None:
    rig.model.issues[ISSUE].level = "100"
    rig.model.projects[ALPHA].groups = ["devs", "staff"]


def role_of_devs_alone(rig: SiteRig) -> None:
    rig.model.projects[ALPHA].groups = []


def restrict_then_widen_role(rig: SiteRig) -> None:
    rig.model.issues[ISSUE].comments["30005"].visibility = ("group", "devs")
    rig.model.projects[ALPHA].role_groups = ["devs", "staff"]


SCENES = {
    "issue: a security level, then the project opened": Scene(
        ISSUE, devs_alone, secure_then_open_project, "/permissionscheme"
    ),
    "comment: a security level, then the project opened": Scene(
        COMMENT, devs_alone, secure_then_open_project, "/permissionscheme"
    ),
    "comment restricted, then more people in a role": Scene(
        COMMENT, role_of_devs_alone, restrict_then_widen_role, f"/project/{ALPHA}/role/"
    ),
}


def make_the_changes_within_one_read(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, scene: Scene
) -> list[bool]:
    done: list[bool] = []
    reading: list[str] = []
    real = JiraConnector.permissions

    async def permissions(self: Any, source: Source, item_ref: ItemRef) -> Any:
        reading.append(item_ref.external_id)
        try:
            return await real(self, source, item_ref)
        finally:
            reading.pop()

    async def request(url: str) -> None:
        if not done and reading and reading[-1] == scene.item and scene.at in url:
            done.append(True)
            scene.changes(rig)

    monkeypatch.setattr(JiraConnector, "permissions", permissions)
    rig.transport.hook = request
    return done


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("name", SCENES)
async def test_nobody_is_let_in(
    rig: SiteRig, monkeypatch: pytest.MonkeyPatch, handler: str, name: str
) -> None:
    scene = SCENES[name]
    scene.before(rig)
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible(scene.item, DEVS)
    assert not await rig.visible(scene.item, STAFF)
    if handler == "sync":
        rig.model.edit(ISSUE)
    done = make_the_changes_within_one_read(rig, monkeypatch, scene)
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert done
    assert not await rig.visible(scene.item, STAFF)
    await rig.sync()
    await rig.reconcile()
    assert not await rig.visible(scene.item, STAFF)
    assert await rig.visible(scene.item, DEVS)
