"""A robots.txt that goes past the bound of M12-77, through the engine on real PostgreSQL
(criterion 3 of ``docs/work/M12-77.md``). Synthetic pages under ``.test`` only."""

from __future__ import annotations

import pytest

from brain.connectors.web.page_policy import CrawlIncomplete

from .crawl_support import html, text
from .known_support import Start
from .robots_reference import BOUND, filled

pytestmark = pytest.mark.anyio

ALL = {"/", "/a", "/b"}


def rules(characters: int) -> list[str]:
    return [f"Disallow: {pattern}" for pattern in filled(lambda n: f"/*w{n:04d}xx", characters)]


async def test_a_robots_txt_that_goes_past_the_bound_deletes_nothing(start: Start) -> None:
    """Its pages stay, are not asked for, and get no evidence. Within the bound they come back.

    With ``Rules(deny_all=True)`` in its place the pass would be complete and its listing empty, and
    the reconcile would delete every page."""
    pages = {"/": html("/a", "/b", title="Home"), "/a": html(title="A"), "/b": html(title="B")}
    async with start(pages) as e:
        await e.sync()
        await e.reconcile()
        assert await e.live() == await e.shown() == ALL
        log = await e.change_log()
        before = e.env.clock()
        e.asked_by()
        e.put({"/robots.txt": text("\n".join(["User-agent: *", *rules(2 * BOUND), "Allow: /"]))})
        await e.sync()
        with pytest.raises(CrawlIncomplete):
            await e.reconcile()
        assert e.asked_by() == []
        assert await e.live() == ALL
        assert await e.change_log() == log
        assert await e.read_since(before) == set()
        e.put({"/robots.txt": text("\n".join(["User-agent: *", *rules(BOUND), "Allow: /"]))})
        await e.sync()
        await e.reconcile()
        assert await e.live() == await e.shown() == await e.read_since(before) == ALL
