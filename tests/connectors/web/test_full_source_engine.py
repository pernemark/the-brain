"""M12-68 through the engine: a source that makes new addresses for ever stops growing.

The real ``sync`` and ``reconcile`` handlers on real PostgreSQL; the replay site and the fake clock
of ``known_support``. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import pytest

from .full_support import area, bound, cost, new_area
from .known_support import Engine, Start

pytestmark = pytest.mark.anyio


async def held(e: Engine) -> set[str]:
    """The live pages with a revision."""
    return {path for path, page in (await e.assets()).items() if page["revision"] is not None}


async def test_a_site_with_new_addresses_for_ever(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 1: every sync and every reconcile finds twelve addresses that were never there."""
    bound(monkeypatch, 40 * cost("/r000/00"))
    async with start(area(new_area(0, 12)), {"max_pages": 10}) as e:
        found: set[str] = set()
        for number in range(12):
            for run, step in ((2 * number, e.sync), (2 * number + 1, e.reconcile)):
                e.put(area(new_area(run, 12)))
                await step()
            now = await held(e)
            assert found <= now
            found = now
        assert len(found) == 40
        assert "deleted" not in {kind for _, kind in await e.change_log()}
