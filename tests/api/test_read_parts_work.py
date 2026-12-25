"""Where the parts of a document are worked on, what a read that has left holds back, and what one
read allocates (M10-15 criterion 9). Real PostgreSQL and the real route; synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from brain.extraction import parts_calc, parts_excerpt
from tests.api.item_support import Item, ItemWorld, item_world
from tests.api.parts_support import LIMIT, MIDDLE, WHOLE_UP_TO, large, pages

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).parents[2]
WORK = {  # everything that parses a part, takes slices of one or cuts a piece
    parts_excerpt: ("_take", "_cut", "_part_of", "_failures", "_scan"),
    parts_calc: ("split_part", "map_body"),
}


@pytest.fixture
async def w(db_url: str) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url) as made:
        yield made


class Watched:
    """The work on the parts: the threads it ran in, how many pieces were at work at once, and with
    ``held`` each piece waits for ``release``. The wait is bounded, so that work on the event loop
    fails a test and does not hang it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, held: bool = False) -> None:
        self.release = threading.Event()
        if not held:
            self.release.set()
        self.threads: dict[str, set[str]] = {}
        self.started = self.inside = self.peak = 0
        self.lock = threading.Lock()
        for module, names in WORK.items():
            for name in names:
                monkeypatch.setattr(module, name, self.noted(name, getattr(module, name)))
        opened = parts_excerpt._Set._open
        monkeypatch.setattr(parts_excerpt._Set, "_open", self.counted(opened))

    def noted(self, name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def work(*args: Any, **kwargs: Any) -> Any:
            self.threads.setdefault(name, set()).add(threading.current_thread().name)
            return real(*args, **kwargs)

        return work

    def counted(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def work(*args: Any, **kwargs: Any) -> Any:
            with self.lock:
                self.started += 1
                self.inside += 1
                self.peak = max(self.peak, self.inside)
            try:
                self.release.wait(20)
                return real(*args, **kwargs)
            finally:
                with self.lock:
                    self.inside -= 1

        return work


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not condition():
            await asyncio.sleep(0)


async def both_ways(w: ItemWorld, item: Item) -> list[str]:
    asked = ({"limit": str(LIMIT)}, {"range": "page=2-300", "limit": str(LIMIT)})
    bodies = await asyncio.gather(*(w.body(item, **params) for params in asked))
    return [body["status"] for body in bodies]


async def test_all_work_is_on_the_one_thread(w: ItemWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole and a place at once, with failures: every step in the thread of the app, one part
    at a time."""
    item = await large(w, pages(WHOLE_UP_TO + 1, failures=3))
    watched = Watched(monkeypatch)

    assert await both_ways(w, item) == ["ok", "ok"]

    assert set(watched.threads) == {name for names in WORK.values() for name in names}
    assert set().union(*watched.threads.values()) == {"read-decode_0"}
    assert (watched.started > 5, watched.peak) == (True, 1)


async def test_a_read_that_left_while_a_part_was_parsed_keeps_its_turn_until_then(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = await large(w, pages(MIDDLE))
    watched = Watched(monkeypatch, held=True)
    gone = asyncio.create_task(w.get(item.asset))
    try:
        await until(lambda: watched.started == 1)
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        assert (watched.inside, w.factory.open) == (1, 0)
        following = asyncio.create_task(both_ways(w, item))
        await until(lambda: len(w.store.gets) == 3 and w.store.inside == 0)
        assert watched.started == 1
    finally:
        watched.release.set()
    assert await following == ["ok", "ok"]
    assert watched.peak == 1


class Holding:
    """A store whose ``at``-th request waits for ``gate``."""

    def __init__(self, inner: Any, at: int) -> None:
        self.inner, self.at, self.gate = inner, at, asyncio.Event()

    async def get(self, key: str, /) -> bytes:
        self.at -= 1
        if self.at == 0:
            await self.gate.wait()
        return bytes(await self.inner.get(key))


@pytest.mark.parametrize("loaded", [1, 2])
async def test_a_read_that_left_while_a_part_was_loaded_leaves_nothing_held(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch, loaded: int
) -> None:
    """At the first part and at a later one."""
    item = await large(w, pages(MIDDLE))
    watched = Watched(monkeypatch)
    w.store.gets.clear()
    w.store.inner = held = Holding(w.store.inner, loaded)
    gone = asyncio.create_task(w.get(item.asset, limit=str(LIMIT)))
    await until(lambda: len(w.store.gets) == loaded and watched.started == loaded - 1)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gone
    assert (watched.inside, w.factory.open, w.store.inside) == (0, 0, 1)
    assert await both_ways(w, item) == ["ok", "ok"]
    held.gate.set()
    await until(lambda: w.store.inside == 0)


def test_what_one_read_allocates_does_not_grow_with_the_document() -> None:
    """In a process of its own: for 16 million characters no more than twice what the document of
    1,000 pages takes, for the whole and at places, with everything the route does to the text."""
    done = subprocess.run(
        [sys.executable, "-m", "tests.api.read_parts_memory"],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    peaks = json.loads(done.stdout)
    assert max(peaks["large"]) <= 2 * max(peaks["pdf"]), peaks
    assert max(peaks["large"]) < 8, peaks
