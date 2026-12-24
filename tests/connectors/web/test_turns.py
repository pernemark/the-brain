"""The web connector gives the event loop a turn wherever it goes through addresses (criterion 4 of
``docs/work/M12-77.md``).

An entry has a fixed cost: the function it calls holds the loop for 10 ms of real time. So on every
machine at least five entries are 50 ms, and a slow one only makes the number between two turns
smaller. Without a turn it is all of them. No test here has a limit in seconds.
"""

from __future__ import annotations

import time

import pytest

from .turns_support import ENTRIES, PLACES, between_turns, costly

pytestmark = pytest.mark.anyio

ENTRY_SECONDS = 0.01
MOST = 8


@pytest.mark.parametrize("name", PLACES)
async def test_the_loop_gets_its_turn(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    place = PLACES[name]
    w = place.site()
    calls = costly(monkeypatch, place.entry, lambda: time.sleep(ENTRY_SECONDS))
    async with between_turns(calls) as found:
        await place.run(w)
    assert sum(found) == len(calls) >= ENTRIES
    assert max(found) <= MOST
