"""What one connector instance observed, and the bodies it holds for ``fetch`` (pure).

``Observations``: the latest outcome and time of each URL this instance requested, by the pass or
by a ``fetch`` or ``permissions`` call. ``observe`` always replaces an earlier entry for the URL
(decision 10 of M04-4: the newest request decides, whoever made it). One entry per step of the
pass, plus at most ``MAX_CALL_OBSERVATIONS`` for URLs only a call requested (the oldest of those
is forgotten first; a forgotten URL is simply requested again).

``HeldBodies``: the ``item`` bodies of the latest ``changes`` call, at most ``BATCH_BYTES`` in all;
a body that does not fit is not held. ``take`` returns and releases a body only for the revision
the caller names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from brain.connectors.web.budget_calc import BATCH_BYTES

MAX_CALL_OBSERVATIONS = 1000


class Observations:
    """The latest observation of each URL, by its text."""

    def __init__(self) -> None:
        self._latest: dict[str, tuple[str, datetime]] = {}
        self._calls: dict[str, None] = {}

    def observe(self, text: str, kind: str, observed_at: datetime, *, call: bool) -> None:
        """Record the newest request for ``text``; it replaces every earlier observation."""
        if text not in self._latest and call:
            if len(self._calls) >= MAX_CALL_OBSERVATIONS:
                oldest = next(iter(self._calls))
                del self._calls[oldest]
                del self._latest[oldest]
            self._calls[text] = None
        self._latest[text] = (kind, observed_at)

    def get(self, text: str) -> tuple[str, datetime] | None:
        return self._latest.get(text)

    def __contains__(self, text: object) -> bool:
        return text in self._latest


@dataclass(frozen=True)
class Held:
    """One body ``changes`` read, with what ``fetch`` needs to return it."""

    revision: str
    content: bytes = field(repr=False)
    media_type: str | None
    title: str | None
    observed_at: datetime


class HeldBodies:
    """The bodies of one ``changes`` call, at most ``BATCH_BYTES``."""

    def __init__(self) -> None:
        self._held: dict[str, Held] = {}
        self._bytes = 0

    def hold(self, text: str, held: Held) -> bool:
        """Hold ``held`` for ``text`` when it fits; ``False`` (and nothing held) otherwise."""
        size = len(held.content)
        if text in self._held or self._bytes + size > BATCH_BYTES:
            return False
        self._held[text] = held
        self._bytes += size
        return True

    def take(self, text: str, revision: str | None) -> Held | None:
        """The body held for ``text`` at ``revision``, released; ``None`` otherwise (a body held
        at another revision is released too)."""
        held = self._held.pop(text, None)
        if held is None:
            return None
        self._bytes -= len(held.content)
        return held if held.revision == revision else None

    @property
    def size(self) -> int:
        return self._bytes
