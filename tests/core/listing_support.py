"""Listings for the tests of the turns in the check of a listing (``docs/work/M12-69.md``).

A listing's entry can hold a field under a key of the connector's own (:class:`ReadKey`), equal to
the field's name: the first comparison, made when the core reads the entry's fields, calls what the
test gave. So a test sees which entry is read when, and lets reading one cost time, without a patch
of the code under test. The entry passes every rule.

Synthetic data only.
"""

from __future__ import annotations

import asyncio
import gc
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any

import pytest

from brain.core import connector_rebuild
from brain.core.connector_api import (
    CheckedConnector,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    ItemRef,
    Source,
)
from brain.core.connector_refusals import CheckedDiscovery
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source

TURN = "a turn"


class ReadKey(str):
    """Equal to the name of a field; the first comparison calls ``on_read``, once."""

    on_read: Callable[[], None] | None

    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        called, self.on_read = self.on_read, None
        if called is not None:
            called()
        return str.__eq__(self, other)


def when_read(entry: DiscoveredItem | DiscoveredCollection, on_read: Callable[[], None]) -> None:
    """``on_read`` is called when the core next reads the fields of ``entry``."""
    own = vars(entry)
    name = "status" if type(entry) is DiscoveredItem else "name"
    key = ReadKey(name)
    key.on_read = None
    own[key] = own.pop(name)
    key.on_read = on_read


def item(name: str, path: str | None = None, collection: str | None = None) -> DiscoveredItem:
    return DiscoveredItem(ItemRef(name, path or f"docs/{name}.md", "r1"), collection, "available")


def items(count: int) -> list[DiscoveredItem]:
    return [item(f"i{n}") for n in range(count)]


def address(number: int, length: int) -> str:
    """A synthetic address of ``length`` characters, another for each number."""
    head = f"site/{number:06d}/"
    return head + "p" * (length - len(head))


def addressed(count: int, length: int) -> Discovery:
    """As a web source lists: the address is the item's id and its path."""
    found = [address(n, length) for n in range(count)]
    return Discovery([], [DiscoveredItem(ItemRef(a, a), None, "available") for a in found])


class Clock:
    """The clock of a test: it moves only when the test moves it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def add(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """The clock of the check, in the test's hand. ``raising=False``: the check of before M12-69
    reads none, and the tests are red on it for what it does."""
    own = Clock()
    monkeypatch.setattr(connector_rebuild, "monotonic", own, raising=False)
    return own


class Lister(FakeConnector):
    """Hands over ``listing``, which it keeps. ``beside`` runs in a task of the connector's own,
    first in the first turn of the check: until then nothing else gets the loop."""

    def __init__(self, listing: Discovery, beside: Callable[[], Awaitable[None]] | None = None):
        super().__init__(FakeBackend())
        self.listing = listing
        self.beside = beside
        self.task: asyncio.Task[None] | None = None

    async def discover(self, source: Source) -> Discovery:
        if self.beside is not None:
            self.task = asyncio.ensure_future(self.beside())
        return self.listing


def checked(connector: FakeConnector) -> CheckedConnector:
    return CheckedConnector(connector, "fake", frozenset({"fake"}))


async def check(
    listing: Discovery, beside: Callable[[], Awaitable[None]] | None = None
) -> CheckedDiscovery:
    """The listing through ``CheckedConnector.discover``."""
    return await checked(Lister(listing, beside)).discover(make_source())


def logged(
    entries: Mapping[str, DiscoveredItem | DiscoveredCollection],
    log: list[str],
    clock: Clock,
    seconds: float,
) -> None:
    """Reading an entry writes its name into ``log`` and costs ``seconds`` of ``clock``."""

    def reader(name: str) -> Callable[[], None]:
        def read() -> None:
            log.append(name)
            clock.add(seconds)

        return read

    for name, entry in entries.items():
        when_read(entry, reader(name))


def named[T](letter: str, entries: Sequence[T]) -> dict[str, T]:
    """The entries as ``i0``, ``i1`` and so on, whatever their own ids are."""
    return {f"{letter}{n}": entry for n, entry in enumerate(entries)}


@asynccontextmanager
async def beside(step: Callable[[], None]) -> AsyncIterator[None]:
    """``step`` once in every turn of the event loop, until the block ends."""

    async def again() -> None:
        while True:
            step()
            await asyncio.sleep(0)

    task = asyncio.create_task(again())
    await asyncio.sleep(0)  # it stands in the loop before the block begins
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@asynccontextmanager
async def holds() -> AsyncIterator[list[float]]:
    """How long the event loop was held between two of its turns, one figure for each piece of
    work, the last one up to the end of the block.

    In CPU seconds of the loop's thread, so another process cannot add to it, and without those of
    Python's garbage collector: a full collection goes through every object of the process, so
    behind some thousand other tests it takes several times as long as a piece of the check.
    """
    found: list[float] = []
    loop_thread = threading.get_ident()
    collected = 0.0  # CPU seconds of the collector on the loop's thread so far
    began = 0.0

    def collector(phase: str, info: dict[str, int]) -> None:
        nonlocal collected, began
        if threading.get_ident() != loop_thread:
            return  # it took none of the loop's CPU seconds
        if phase == "start":
            began = time.thread_time()
        else:
            collected += time.thread_time() - began

    def worked() -> float:
        return time.thread_time() - collected

    last = 0.0

    def step() -> None:
        nonlocal last
        now = worked()
        found.append(now - last)
        last = now

    gc.callbacks.append(collector)
    try:
        async with beside(step):
            found.clear()
            yield found
            await asyncio.sleep(0)  # the turn that ends the last piece
    finally:
        gc.callbacks.remove(collector)


def facts(error: BaseException) -> tuple[Any, ...]:
    return (type(error), str(error), error.__cause__, error.__context__)
