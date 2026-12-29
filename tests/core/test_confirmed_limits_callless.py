"""A rate limit at each call of a run, for a connector without ``still_gives``
(``tests.core.confirm_limits``). SYNTHETIC FIXTURES."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from brain.core.connector_api import ItemDenied, ItemGone
from tests.core.confirm_limits import WHO, limit_after_gone_or_denied, limit_at_each_call
from tests.core.confirm_support import Callless
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Callless) as made:
        yield made


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("who", list(WHO))
async def test_a_limit_at_each_call(rig: Rig, handler: str, who: str) -> None:
    await limit_at_each_call(rig, handler, who)


@pytest.mark.parametrize("answer", [ItemGone, ItemDenied])
@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_a_limit_after_gone_or_denied(
    rig: Rig, handler: str, answer: type[Exception]
) -> None:
    await limit_after_gone_or_denied(rig, handler, answer)
