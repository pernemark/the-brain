"""A rate limit of the whole synthetic site (M06-9 tests). Synthetic: see ``server.py``.

``Limit`` answers chosen requests of a ``LiveTransport`` with 429 and keeps every request with the
time of the test's clock at its sending; ``Sleeps`` is the connector's injected sleep, which moves
that clock.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from brain.connectors.confluence.connector import ConfluenceConnector
from brain.core.connector_api import CheckedConnector, ItemRef, Registry, Source

from .model import LiveTransport, Model, Pairs, SiteReads, live, small_site
from .server import NOW, source

CANARY = "CONF-CANARY-429"
ITEM = ItemRef("att2001", "ALPHA/x")  # on 1003, under 1002 (restricted) and 1001


class Ticking:
    """Strictly increasing: a millisecond per reading."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


@dataclass
class Sleeps:
    clock: Ticking
    slept: list[float] = field(default_factory=list)

    async def __call__(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock.now += timedelta(seconds=seconds)


@dataclass
class Limit:
    """429 with ``headers`` for the sendings whose number (from 0) is in ``at``."""

    clock: Ticking
    at: Collection[int] = ()
    headers: Pairs = ()
    asked: list[tuple[str, datetime]] = field(default_factory=list)

    def __call__(self, url: str) -> Pairs | None:
        number = len(self.asked)
        self.asked.append((url, self.clock.now))
        return self.headers if number in self.at else None

    def reset(self, at: Collection[int], *headers: tuple[str, str]) -> None:
        self.at, self.headers = at, headers
        self.asked.clear()


@dataclass
class World:
    model: Model
    transport: LiveTransport
    reads: SiteReads
    limit: Limit
    sleeps: Sleeps
    inner: ConfluenceConnector
    checked: CheckedConnector
    source: Source


def world() -> World:
    """The small site with a restriction on 1002, so members of groups are read too."""
    clock = Ticking()
    model = small_site()
    model.restrict("1002", groups=["devs"], users=["u-dan"])
    transport = live(model)
    limit = Limit(clock)
    transport.limit = limit
    reads, sleeps = SiteReads(clock), Sleeps(clock)
    inner = ConfluenceConnector(reads, clock, sleeps)
    registry = Registry()
    registry.register("confluence", lambda: inner)
    given = source(transport, *model.configured)
    checked = registry.get("confluence")()
    return World(model, transport, reads, limit, sleeps, inner, checked, given)


Call = Callable[[World], Awaitable[object]]
CALLS: dict[str, Call] = {
    "discover": lambda w: w.checked.discover(w.source),
    "changes": lambda w: w.checked.changes(w.source, None),
    "fetch page": lambda w: w.checked.fetch(w.source, ItemRef("1003", "ALPHA/x")),
    "fetch attachment": lambda w: w.checked.fetch(w.source, ITEM),
    "permissions page": lambda w: w.checked.permissions(w.source, ItemRef("1003", "ALPHA/x")),
    "permissions attachment": lambda w: w.checked.permissions(w.source, ITEM),
}
