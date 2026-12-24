"""Helpers of the M12-68 tests: a source at the bound of what its known pages may take.

The bound is lowered to a few pages, given by their paths or addresses. Synthetic pages under
``.test`` only.
"""

from __future__ import annotations

import logging

import pytest

from brain.connectors.web import budget_calc

from .crawl_support import SITE, Page, html

FULL = "web source is full"


def cost(*pages: str) -> int:
    """What the known pages take, each named by its path on ``SITE`` or its whole address."""
    texts = [SITE + page if page.startswith("/") else page for page in pages]
    return sum(6 * len(text) + 1792 for text in texts)


def bound(monkeypatch: pytest.MonkeyPatch, taken: int) -> None:
    """A source may hold ``taken`` bytes of known pages."""
    monkeypatch.setattr(budget_calc, "KNOWN_URL_BYTES", taken, raising=False)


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
