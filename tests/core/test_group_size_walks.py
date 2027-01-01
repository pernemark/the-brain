"""The random walks of M12-100 (``tests.core.confirm_walk``) with each run at a random attempt of
its job, so with each size of ``docs/work/M12-116.md`` and its growth. SYNTHETIC FIXTURES.
"""

from __future__ import annotations

import dataclasses
import random
from typing import Any

import pytest

from tests.core import engine_support
from tests.core.confirm_walk import run_walks

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("connector", ["without the call", "with the call", "from a copy"])
async def test_the_walks_hold_at_each_attempt(
    engine_url: str, monkeypatch: pytest.MonkeyPatch, connector: str
) -> None:
    attempts = random.Random(116)
    made = engine_support.make_job

    def at_an_attempt(*args: Any) -> Any:
        return dataclasses.replace(made(*args), attempts=attempts.randrange(1, 6))

    monkeypatch.setattr(engine_support, "make_job", at_an_attempt)
    await run_walks(engine_url, monkeypatch, connector, 0)
