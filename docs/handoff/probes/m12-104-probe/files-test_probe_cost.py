from __future__ import annotations
from collections import Counter
from typing import Any
import pytest
from psycopg_pool import AsyncConnectionPool
from brain.connectors.files import FileShareConnector
from tests.connectors.files import smb_support
from tests.connectors.files.measure_reconcile import _rig, _tree, area, engine_url
__all__ = ["area", "engine_url"]
pytestmark = pytest.mark.anyio

@pytest.mark.parametrize(("files", "depth"), [(200, 5), (200, 3)])
async def test_first_sync(engine_url, area, monkeypatch, files, depth):
    _tree(area.root, files, depth)
    pool: Any = AsyncConnectionPool(engine_url, min_size=1, max_size=4, timeout=60, open=False)
    await pool.open(wait=True)
    wires = smb_support.count_wires(monkeypatch); asked, calls = Counter(), Counter(); on = [False]
    try:
        rig = await _rig(engine_url, area, pool, monkeypatch)
        for name in ("changes", "discover", "fetch", "permissions", "permissions_of"):
            real = getattr(FileShareConnector, name)
            def make(real, name):
                async def call(*a, **k):
                    was = wires.total()
                    try: return await real(*a, **k)
                    finally: asked[name] += wires.total() - was; calls[name] += 1
                return call
            monkeypatch.setattr(FileShareConnector, name, make(real, name))
        await rig.sync()
        print("FIRST SYNC", files, depth, {n: (calls[n], round(asked[n] / files, 1)) for n in calls}, round(sum(asked.values()) / files, 1))
        asked.clear(); calls.clear()
        await rig.reconcile()
        print("RECONCILE", files, depth, {n: (calls[n], round(asked[n] / files, 1)) for n in calls}, round(sum(asked.values()) / files, 1))
    finally:
        await pool.close()
