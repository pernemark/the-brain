"""M12-53 through the engine: what a reconcile leaves of a site that no pass sees whole.

The real ``sync`` and ``reconcile`` handlers on real PostgreSQL; the replay site and the fake clock
of ``known_support``. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest

from .crawl_support import SITE, Page, html, status
from .known_support import Engine, engine, sitemap

pytestmark = pytest.mark.anyio

Start = Callable[..., AbstractAsyncContextManager[Engine]]
MAP = {"sitemaps": [{"url": f"{SITE}/sitemap.xml"}]}


@pytest.fixture
def start(migrated_database_url: str, monkeypatch: pytest.MonkeyPatch) -> Start:
    def build(*args: Any, **kwargs: Any) -> AbstractAsyncContextManager[Engine]:
        return engine(migrated_database_url, monkeypatch, *args, **kwargs)

    return build


def tree() -> dict[str, Page]:
    """``/`` links ``/a`` and ``/b``, ``/a`` links ``/a1``, ``/a1`` links ``/a2``; ``/only`` stands
    in the sitemap alone."""
    return {
        "/": html("/a", "/b", title="Home"),
        "/a": html("/a1", title="A"),
        "/b": html(title="B"),
        "/a1": html("/a2", title="A1"),
        "/a2": html(title="A2"),
        "/only": html(title="Only"),
        "/sitemap.xml": sitemap("/only"),
    }


ALL = {"/", "/a", "/b", "/a1", "/a2", "/only"}
CUTS: dict[str, tuple[dict[str, Any], dict[str, Page]]] = {
    "max_pages": ({"max_pages": 3}, {}),
    "max_depth": ({"max_depth": 1}, {}),
    "sitemap 503": ({}, {"/sitemap.xml": status(503)}),
    "sitemap 404": ({}, {"/sitemap.xml": status(404)}),
}


@pytest.mark.parametrize("cut", CUTS)
async def test_a_page_that_a_cut_pass_did_not_reach_stays(start: Start, cut: str) -> None:
    """Criterion 1."""
    config, changed = CUTS[cut]
    async with start(tree(), MAP) as e:
        await e.sync()
        assert await e.live() == await e.shown() == ALL
        await e.configure(**config)
        for path, page in changed.items():
            e.w.transport.pages[SITE + path] = page
        await e.sync()
        before = e.env.clock()
        log = await e.change_log()
        await e.reconcile()
        assert await e.live() == ALL
        assert await e.read_since(before) == ALL
        assert await e.shown() == ALL
        before = e.env.clock()
        await e.reconcile()
        assert await e.change_log() == log
        assert await e.shown() == ALL == await e.read_since(before)
