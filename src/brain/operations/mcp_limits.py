"""How often the tools of the operator MCP server may be called (``docs/work/M13-15.md`` decision
9): constants for the endpoint as a whole, not for a client. The console's own routes, which have
the same listener, are not counted and not held back.

A statement that such a call left in the server (``brain.core.own_task``) takes one of
the places at once until it has ended.

Counted in the memory of the one console process, so they begin anew with it.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final

CALLS_A_MINUTE: Final = 120
AT_ONCE: Final = 4
MINUTE: Final = 60.0


class RateLimited(Exception):
    """The call is over a limit; ``seconds`` to wait, at least one. Fixed text."""

    def __init__(self, seconds: int) -> None:
        super().__init__("too many tool calls")
        self.seconds = seconds


class Limits:
    """Built once per app. Holds times and a count, nothing of a call."""

    def __init__(
        self, lost: Callable[[], int], clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._lost = lost
        self._clock = clock
        self._begun: deque[float] = deque()
        self._running = 0

    @contextmanager
    def call(self) -> Iterator[None]:
        """Around one call; :class:`RateLimited` when it is over a limit. Such a call counts for
        neither: a client that waits as it was told is let in."""
        now = self._clock()
        while self._begun and now - self._begun[0] >= MINUTE:
            self._begun.popleft()
        if len(self._begun) >= CALLS_A_MINUTE:
            raise RateLimited(max(1, math.ceil(self._begun[0] + MINUTE - now)))
        if self._running + self._lost() >= AT_ONCE:
            raise RateLimited(1)
        self._begun.append(now)
        self._running += 1
        try:
            yield
        finally:
            self._running -= 1
