"""Random walks over the real handlers, with fixed seeds (``docs/work/M12-100.md`` criterion 12):
the source changes between any two calls, and any call can fail or meet the rate limit. Here a
connector with ``still_gives`` whose ``fetch`` answers from a copy. ``tests.core.confirm_walk``
holds the source, the ledger and the runs; each connector has a file of its own, so that CI can
share them out.

SYNTHETIC FIXTURES.
"""

from __future__ import annotations

import pytest

from tests.core.confirm_walk import run_walks

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("part", range(5))
async def test_walks(engine_url: str, monkeypatch: pytest.MonkeyPatch, part: int) -> None:
    await run_walks(engine_url, monkeypatch, "from a copy", part)
