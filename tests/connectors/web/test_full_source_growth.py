"""What lets a source go over its bound, again and again (``docs/work/M12-68.md``, the amendment
after the review of PR #670): a page that moves is one out and one in, and the two are not one
transaction. A reconcile writes what is new first and deletes last; a sync and a reconcile at once
each see the page before the other's write.

Engine tests on PostgreSQL with the replay site. The site redirects some held pages, each request to
an address that it never gave before. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from itertools import count
from typing import Any

import pytest

from brain.connectors.web import budget_calc
from brain.core import reconcile
from brain.core.catalog import checkpoints
from brain.core.fetch_adapters import Hop

from .crawl_support import html, redirect
from .full_support import bound, cost, held
from .known_support import Engine, Start, path_of

pytestmark = pytest.mark.anyio

ROUNDS = 12
MOVING = 3  # pages that a round moves
ONE = cost("/u000")


class Moves:
    """The site. ``/`` links the pages of the round, and each of them links ``/cut``, which is too
    deep: no pass sees the site whole. While ``on``, a page of the round redirects."""

    def __init__(self, e: Engine) -> None:
        self.on = False
        self.paths: Sequence[str] = ()
        self._e = e
        self._new = count()
        self._send = e.w.transport.send

    def page(self) -> str:
        """A page at an address that was never given before."""
        path = f"/u{next(self._new):03d}"
        self._e.put({path: html("/cut", title=path)})
        return path

    async def link(self) -> None:
        pages = sorted(path for path in await held(self._e) if path.startswith("/u"))
        self.paths = pages[-MOVING:]
        self._e.put({"/": html(*self.paths, title="Home")})

    async def send(self, hop: Hop) -> Any:
        path = path_of(hop.url.text)
        if self.on and path in self.paths:
            kept = self._e.w.transport.pages[hop.url.text]
            self._e.put({path: redirect(self.page())})
            try:
                return await self._send(hop)
            finally:
                self._e.w.transport.pages[hop.url.text] = kept
        return await self._send(hop)


async def nothing(e: Engine, site: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    await e.sync()
    await e.reconcile()


async def cut(e: Engine, site: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reconcile that ends after what is new and before what is gone."""
    whole = reconcile._write

    async def write(env: Any, w: Any, totals: Any, units: Any) -> None:
        if any(unit.delete for unit in units):
            raise RuntimeError("no more")
        await whole(env, w, totals, units)

    with monkeypatch.context() as patch:
        patch.setattr(reconcile, "_write", write)
        with pytest.raises(RuntimeError, match="no more"):
            await e.reconcile()


async def at_once(e: Engine, site: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sync and a reconcile, as in two worker processes: the reconcile has read the site before
    the sync commits."""
    collections, save, listed = reconcile._collections, checkpoints.save, asyncio.Event()

    async def after_the_pass(*args: Any) -> None:
        listed.set()
        await collections(*args)

    async def wait_and_save(*args: Any, **kwargs: Any) -> None:
        await asyncio.wait_for(listed.wait(), 20)
        await save(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(reconcile, "_collections", after_the_pass)
        patch.setattr(checkpoints, "save", wait_and_save)
        await asyncio.gather(e.sync(), e.reconcile())


Event = Callable[[Engine, Moves, pytest.MonkeyPatch], Awaitable[None]]


@pytest.mark.parametrize(("event", "passes"), [(nothing, 0), (cut, 1), (at_once, 2)])
async def test_pages_that_move_do_not_grow_the_source_without_end(
    event: Event, passes: int, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In each round the event, and then a sync and a reconcile that nothing disturbs. The source
    may be over the bound by one pass, and by what the passes of one more event add.

    Without that limit each event left its three pages: 41 live pages after these twelve rounds,
    and twice as many after each round when every held page moved (review of PR #670: 9, 17, 33, 65,
    129, 257)."""
    one_pass = 8 * ONE
    async with start({"/": html(title="Home")}, {"max_depth": 1}) as e:
        site = Moves(e)
        monkeypatch.setattr(e.w.transport, "send", site.send)
        e.put({"/": html(*(site.page() for _ in range(4)), title="Home"), "/cut": html(title="C")})
        await e.sync()
        monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", one_pass)
        bound(monkeypatch, cost(*await held(e)))
        found = []
        most = budget_calc.KNOWN_URL_BYTES + (one_pass + passes * MOVING * ONE if passes else 0)
        for _ in range(ROUNDS):
            await site.link()
            site.on = True
            for step in (partial(event, e, site, monkeypatch), e.sync, e.reconcile):
                await step()
                site.on = False
                found.append(cost(*await held(e)))
        assert max(found) <= most, [taken // ONE for taken in found]
        if passes:
            assert max(found) > budget_calc.KNOWN_URL_BYTES + ONE  # else the test shows nothing
