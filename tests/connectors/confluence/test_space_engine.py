"""A space's groups through the real ``sync`` and ``reconcile`` with the factory's own reads
(M06-19 criteria 1, 5 and 8). Real PostgreSQL; the stateful synthetic site of 9.1."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path

import pytest

from .engine_support import SiteRig, site_rig
from .model import ALL_ITEMS, Model, small_site
from .server import group, user

pytestmark = pytest.mark.anyio

DEVS, STAFF, OTHERS = group("devs"), group("staff"), group("others")
BETA = ("1101", "att2101")
ALPHA = tuple(item for item in ALL_ITEMS if item not in BETA)


def two_groups(stamp: Callable[[], datetime]) -> Model:
    model = small_site(stamp)
    model.groups["others"] = ["u-zed"]
    model.viewers = {"ALPHA": ["Devs", "staff"], "BETA": ["team/a 100%"]}
    model.groups["team/a 100%"] = []
    return model


@pytest.fixture
async def documented(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SiteRig]:
    async with site_rig(engine_url, tmp_path, monkeypatch, two_groups, documented=True) as made:
        yield made


async def seen(rig: SiteRig, principal: str) -> set[str]:
    return {item for item in ALL_ITEMS if await rig.visible(item, principal)}


async def test_the_groups_of_a_space_see_it(documented: SiteRig) -> None:
    documented.model.restrict("1005", groups=["devs", "others"])
    await documented.sync()
    assert await seen(documented, DEVS) == set(ALPHA)
    assert await seen(documented, STAFF) == set(ALPHA) - {"1005"}
    assert await seen(documented, group("team/a 100%")) == set(BETA)
    for nobody in (OTHERS, group("leads"), user("u-ann"), user("u-dan")):
        assert await seen(documented, nobody) == set()


async def test_a_group_that_loses_the_space(documented: SiteRig) -> None:
    await documented.sync()
    assert await seen(documented, STAFF) == set(ALPHA)
    documented.model.viewers["ALPHA"] = ["Devs"]
    await documented.reconcile()
    assert await seen(documented, STAFF) == set()
    assert await seen(documented, DEVS) == set(ALPHA)


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_rights_at_one_moment(documented: SiteRig, handler: str) -> None:
    """Between two requests of one read the page is restricted, then its space is opened for a
    group: nobody of that group sees the page (M12-104)."""
    documented.model.viewers["ALPHA"] = ["devs"]
    await documented.sync()
    assert await documented.visible("1005", DEVS)
    if handler == "sync":
        documented.model.edit("1005")
    reading: list[str] = []
    done: list[bool] = []

    def last_is_item() -> bool:
        return bool(reading) and "content/1005/" in reading[-1]

    async def request(url: str) -> None:
        if "/restriction/" in url:
            reading.append(url)
        elif not done and url.endswith("/space/ALPHA/permissions") and last_is_item():
            done.append(True)
            documented.model.restrict("1005", groups=["devs"])
            documented.model.viewers["ALPHA"] = ["devs", "staff"]

    documented.transport.hook = request
    await (documented.sync() if handler == "sync" else documented.reconcile())
    assert done
    assert not await documented.visible("1005", STAFF)
    await documented.reconcile()
    assert not await documented.visible("1005", STAFF)
    assert await documented.visible("1005", DEVS)
