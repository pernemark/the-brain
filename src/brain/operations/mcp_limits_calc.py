"""How many of something began within a time that moves on (``docs/work/M13-15.md`` decision 9,
``docs/work/M13-17.md`` decision 5). Pure: the time is given."""

from __future__ import annotations

import math
from collections import deque


class Window:
    """At most ``most`` places in any ``seconds``, wherever they begin. Only what is let in takes
    one: whoever waits as long as it is told is not told to wait again because it asked."""

    def __init__(self, most: int, seconds: float) -> None:
        self._most = most
        self._seconds = seconds
        self._taken: deque[tuple[float]] = deque()

    def wait(self, now: float) -> int:
        """The whole seconds until a place is free, at least one; 0 when there is one now."""
        while self._taken and now - self._taken[0][0] >= self._seconds:
            self._taken.popleft()
        if len(self._taken) < self._most:
            return 0
        return max(1, math.ceil(self._taken[0][0] + self._seconds - now))

    def take(self, now: float) -> object:
        """A place from ``now`` on, once :meth:`wait` has said 0."""
        place = (now,)
        self._taken.append(place)
        return place

    def give_back(self, place: object) -> None:
        """For what turned out to be nothing. One that is over already is no longer there."""
        for number, each in enumerate(self._taken):
            if each is place:  # two can have the same time
                del self._taken[number]
                return
