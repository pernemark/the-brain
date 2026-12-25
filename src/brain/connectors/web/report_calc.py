"""The report of one crawl pass (pure; criterion 8 of M04-4).

``CrawlReport.counts`` merges the frontier's refusals, the sitemap reader's counts and the driver's
page reasons (``page_policy.PAGE_REASONS``). ``complete`` is false when the frontier or the sitemap
read was incomplete, or when a page or the target of its redirect was too large or refused, a page
failed, a host was given up, a page's links were truncated or a URL was refused for the pass's URL
budget. ``transient`` is true when a page fetch failed, a host was given up or a robots.txt was
unreachable: such a pass observed no deletion (decision 7). ``not complete`` is the ``partial`` flag
of the connector's ``Discovery`` and ``ChangeBatch`` values, which gives callers
``scope_incomplete`` (M04-22).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from brain.core import connector_api

INCOMPLETE = frozenset(
    {
        "too_large",
        "fetch_refused",
        "fetch_failed",
        "host_unavailable",
        "links_truncated",
        "url_budget",
    }
)
TRANSIENT = frozenset({"fetch_failed", "host_unavailable", "robots_unreachable"})
MAX_CODE_LENGTH = 40
_CODE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz_")


@dataclass(frozen=True)
class CrawlReport:
    """Counts by reason, whether the pass saw the whole site, and whether a failure was
    transient (exact types)."""

    counts: Mapping[str, int]
    complete: bool
    transient: bool

    def __post_init__(self) -> None:
        ok = (
            type(self.counts) is MappingProxyType
            and all(_code(key) for key in self.counts)
            and all(type(value) is int and value > 0 for value in self.counts.values())
            and type(self.complete) is bool
            and type(self.transient) is bool
        )
        if not ok:
            raise connector_api.InvalidValue("not a crawl report")


def _code(reason: object) -> bool:
    return (
        type(reason) is str
        and connector_api.text_ok(reason, connector_api.MAX_REASON_BYTES)
        and 1 <= len(reason) <= MAX_CODE_LENGTH
        and set(reason) <= _CODE_CHARS
    )


def build_report(
    frontier: tuple[Mapping[str, int], bool],
    sitemap: tuple[Mapping[str, int], bool],
    pages: Mapping[str, int],
) -> CrawlReport:
    """The report of a pass from the frontier's and the sitemap reader's counts and whether each
    was complete, and the driver's page counts (see the module docstring)."""
    merged: Counter[str] = Counter()
    for counts in (frontier[0], sitemap[0], pages):
        for reason, count in counts.items():
            if not _code(reason) or type(count) is not int or count < 0:
                raise connector_api.InvalidValue("a count is not a reason code and a number")
            merged[reason] += count
    counts = {reason: merged[reason] for reason in sorted(merged) if merged[reason] > 0}
    complete = (
        frontier[1] is True
        and sitemap[1] is True
        and not any(reason in INCOMPLETE for reason in counts)
    )
    transient = any(reason in TRANSIENT for reason in counts)
    return CrawlReport(MappingProxyType(counts), complete, transient)
