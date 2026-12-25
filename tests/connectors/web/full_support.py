"""Helpers of the M12-68 tests: a source at the bound of what its known pages may take.

The bound is lowered to a few pages, given by their paths or addresses. Synthetic pages under
``.test`` only.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pytest

from brain.connectors.web import budget_calc
from brain.connectors.web.connector import WebConnector
from brain.core import connector_api

from .crawl_support import ROBOTS_OPEN, SITE, Page, Web, drain, html, web
from .known_support import ChangingTransport, Engine, addressed, path_of

FULL = "web source is full"


def cost(*pages: str) -> int:
    """What the known pages take, each named by its path on ``SITE`` or its whole address."""
    texts = [SITE + page if page.startswith("/") else page for page in pages]
    return sum(6 * len(text) + 1792 for text in texts)


def bound(monkeypatch: pytest.MonkeyPatch, taken: int) -> None:
    """A source may hold ``taken`` bytes of known pages."""
    monkeypatch.setattr(budget_calc, "KNOWN_URL_BYTES", taken)


def new_area(run: int, count: int) -> list[str]:
    """The addresses that one run of the site gives; no other run gives any of them."""
    return [f"/r{run:03d}/{n:02d}" for n in range(count)]


def area(paths: list[str], *more: str) -> dict[str, Page]:
    """``/`` links ``more`` and then ``paths``, each a page of its own."""
    return {"/": html(*more, *paths, title="Home")} | {path: html(title=path) for path in paths}


def left_out(caplog: pytest.LogCaptureFixture) -> list[int]:
    """The numbers in the warnings of decision 7 since the last call."""
    found = [r.__dict__["fields"]["count"] for r in caplog.records if r.getMessage() == FULL]
    assert all(r.levelno == logging.WARNING for r in caplog.records if r.getMessage() == FULL)
    caplog.clear()
    return found


def full(
    monkeypatch: pytest.MonkeyPatch,
    pages: Mapping[str, Page],
    known: Sequence[str],
    room: int = 0,
    *,
    max_item_bytes: int = connector_api.SourceLimits().max_item_bytes,
    **config: Any,
) -> Web:
    """A source that holds ``known``, each with a revision, and has ``room`` bytes left."""
    served = addressed({"/robots.txt": ROBOTS_OPEN} | dict(pages))
    w = web(served, config, max_item_bytes=max_item_bytes, transport_type=ChangingTransport)
    w.view.add(*addressed(dict.fromkeys(known, Page())))
    bound(monkeypatch, cost(*known) + room)
    return w


@dataclass
class Seen:
    """What one run said about the pages, by path: those it reported or listed with a revision,
    those it reported deleted (``changes`` alone) and those it listed ``skipped`` without one."""

    items: set[str]
    deleted: set[str]
    skipped: set[str]
    partial: bool


async def by_changes(w: Web, connector: WebConnector | None = None, start: str = "") -> Seen:
    """One pass of ``changes``, from the checkpoint ``start``."""
    batches, _ = await drain(connector or w.connector(), w.source, start or None)
    seen = Seen(set(), set(), set(), batches[-1].partial)
    for change in (change for batch in batches for change in batch.changes):
        kinds = seen.deleted if change.kind == "deleted" else seen.items
        kinds.add(path_of(change.external_id))
    return seen


async def by_discover(w: Web) -> Seen:
    found = await w.connector().discover(w.source)
    seen = Seen(set(), set(), set(), found.partial)
    for item in found.items:
        kinds = seen.skipped if item.ref.source_revision is None else seen.items
        kinds.add(path_of(item.ref.external_id))
    return seen


Run = Callable[[Web], Awaitable[Seen]]
BOTH_RUNS = pytest.mark.parametrize("run", [by_changes, by_discover])


def write(w: Web, seen: Seen) -> None:
    """The catalog after a sync that reported ``seen``."""
    w.view.add(*addressed(dict.fromkeys(seen.items, Page())))
    for path in addressed(dict.fromkeys(seen.deleted, Page())):
        w.view.delete(path)


async def held(e: Engine) -> set[str]:
    """The live pages with a revision."""
    return {path for path, page in (await e.assets()).items() if page["revision"] is not None}
