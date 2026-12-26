"""A small, fixed part of the random orders of ``refused_random`` (``docs/work/M12-95.md``)."""

from __future__ import annotations

import pytest

from tests.core.refused_random import explore
from tests.core.retired_support import hold_rig

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("seed", range(6))
async def test_a_random_order_shows_nobody_what_the_source_did_not_give(
    engine_url: str, seed: int
) -> None:
    async with hold_rig(engine_url) as hold:
        await explore(hold, seed)
