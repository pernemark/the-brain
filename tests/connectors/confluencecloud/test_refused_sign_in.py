"""A Confluence Cloud item is gone only while an account is signed in (M06-23 criterion 5).
Synthetic."""

from __future__ import annotations

import contextlib
from typing import Any

import pytest

from brain.core.connector_api import ConnectorError, ItemGone, ItemRef, PermissionUnknown

from .engine_support import SiteRig
from .server import Cloud, Model, checked, small_model, source

pytestmark = pytest.mark.anyio

IDS = ("10", "blog20", "att30")
ALL = ("10", "11", "blog20", "12", "13", "att30")
EXPIRED = ("anonymous", "401")


def _expire(cloud: Cloud, how: str) -> None:
    """The token expired: the items answer 404, and nobody is signed in."""
    cloud.model = Model(spaces=cloud.model.spaces)
    if how == "401":
        cloud.fail = {"/user/current": 401}
    else:
        cloud.account = {"type": "anonymous"}


@pytest.mark.parametrize("ident", IDS)
async def test_a_404_with_a_good_token_is_gone(ident: str) -> None:
    cloud = Cloud(Model(spaces=small_model().spaces))
    for call in (checked().fetch, checked().permissions):
        with pytest.raises(ItemGone):
            await call(source(cloud), ItemRef(ident, "ENG/x"))
        assert cloud.paths()[-1].endswith("/user/current")


@pytest.mark.parametrize("how", EXPIRED)
@pytest.mark.parametrize("ident", IDS)
async def test_a_404_with_an_expired_token_is_not_gone(ident: str, how: str) -> None:
    """Mutation: gone without the question."""
    cloud = Cloud(small_model())
    _expire(cloud, how)
    ref = ItemRef(ident, "ENG/x")
    with pytest.raises(ConnectorError) as fetched:
        await checked().fetch(source(cloud), ref)
    assert not isinstance(fetched.value, ItemGone)
    with pytest.raises(PermissionUnknown):
        await checked().permissions(source(cloud), ref)


@pytest.mark.parametrize("how", EXPIRED)
async def test_a_token_that_expires_after_the_listing_deletes_nothing(
    rig: SiteRig, how: str
) -> None:
    await rig.sync()
    await rig.reconcile()
    cloud = rig.cloud

    async def kept() -> dict[str, tuple[Any, ...]]:
        # All but the current evidence, which becomes unknown.
        return {ident: (await rig.asset(ident))[:-1] for ident in ALL}

    before = await kept()
    expired = False

    async def expire(path: str) -> None:
        nonlocal expired
        item_read = path.rsplit("/", 1)[0].endswith(("/pages", "/blogposts", "/attachments"))
        if item_read and not expired:
            expired = True
            _expire(cloud, how)

    cloud.hook = expire
    with contextlib.suppress(ConnectorError):
        await rig.reconcile()
    assert expired
    assert await kept() == before
