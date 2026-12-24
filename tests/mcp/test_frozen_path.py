"""A frozen path to the database and the MCP tool ``read`` (M12-56 criterion 2 of
``docs/work/M12-56.md``). Real PostgreSQL behind ``brain.testing.freezing_proxy``; the read API has
its own pool; synthetic data only.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from tests.api.frozen_support import LIMIT, frozen_app
from tests.api.item_support import item_world
from tests.mcp.support import Mcp, mcp_over

pytestmark = pytest.mark.anyio


async def test_read_is_unavailable_within_the_bound(db_url: str, tmp_path: Path) -> None:
    async with item_world(db_url) as world:
        item = await world.item()
        store = world.extraction.store
    async with frozen_app(db_url, tmp_path, store, running=mcp_over) as app:
        mcp = app.served
        assert isinstance(mcp, Mcp)
        arguments = {"asset": str(item.asset)}
        assert not (await mcp.call("read", arguments)).error
        app.store.stuck = True
        started = time.monotonic()
        asked = asyncio.create_task(mcp.call("read", arguments))
        async with asyncio.timeout(LIMIT):
            await app.store.entered.wait()
        app.proxy.freeze()
        done, _ = await asyncio.wait({asked}, timeout=LIMIT)
        if not done:
            app.proxy.thaw()
        told = await asked
        assert (told.text, told.error) == ("unavailable", True)
        assert time.monotonic() - started < LIMIT
        assert (app.factory.open, app.timeouts()) == (0, 1)
