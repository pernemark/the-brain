"""The running loop's own clock, which a test can move on (M12-128). A hold bound, and every other
time limit of the loop, then passes when a run is where the test wants it, not when a slow machine
lets it. ``tests/api/walk_clock.py`` is the separate clock of the turns of ``related``."""

from __future__ import annotations

import asyncio

import pytest


class LoopClock:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ahead = 0.0
        loop = asyncio.get_running_loop()
        self._real = loop.time
        monkeypatch.setattr(loop, "time", self.time)

    def time(self) -> float:
        return self._real() + self.ahead

    def pass_seconds(self, seconds: float) -> None:
        self.ahead += seconds

    def pass_to(self, when: float) -> None:
        """Move on to ``when``, in the loop's clock; nothing when it is already past it."""
        self.ahead += max(0.0, when - self.time())
