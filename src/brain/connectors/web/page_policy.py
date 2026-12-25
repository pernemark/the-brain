"""What one page request means for the crawl (pure; criterion 6 of M04-4).

Each popped URL gets exactly one outcome of ``OUTCOMES``:

- ``item``: 2xx, the final URL equal to the requested one, no ``noindex``, the first of its digest
  in the pass (``changes``: ``added``; ``discover``: ``available``);
- ``duplicate``: as ``item``, but an earlier URL of the pass had the same digest (``deleted``);
- ``noindex``: 2xx with ``noindex`` or ``none`` in an ``X-Robots-Tag`` or a robots meta element
  that names no agent or the crawler's product token (``deleted``);
- ``redirected``: the page itself answered with a redirect, and what came at its end is not taken
  for the page: the final URL differs from the requested one, whatever the status, or it is another
  spelling that can lead elsewhere (M12-59), or the target was refused or over the limit and gave
  nothing (M12-48) (``deleted``);
- ``gone``: 404 or 410; ``denied``: 401 or 403 (both ``deleted``);
- ``too_large``: ``ResponseTooLarge`` (``added`` under the marker revision ``TOO_LARGE``, which
  names no content; ``discover``: ``skipped``);
- ``refused``: ``FetchRefused``, and nothing shows that the page itself answered (no change;
  ``discover``: ``skipped``);
- ``failed``: 429 or 5xx after the polite fetcher's retries, any other status, or a
  ``FetchFailed`` other than ``ResponseTooLarge``; ``unavailable``: ``HostUnavailable`` (no change;
  ``discover`` raises ``CrawlIncomplete``, decision 7).

Gone, denied, redirected, ``noindex`` and duplicate pages are deletion outcomes: never listed by
``discover``, so reconciliation deletes them too (decision 6). Every error here has fixed text.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

from brain.connectors.web.html_policy import directive_flags
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

OUTCOMES = (
    "item",
    "duplicate",
    "noindex",
    "redirected",
    "gone",
    "denied",
    "too_large",
    "refused",
    "failed",
    "unavailable",
)
PAGE_REASONS = (
    "duplicate_content",
    "noindex",
    "redirected",
    "redirect_out_of_scope",
    "gone",
    "denied",
    "too_large",
    "fetch_refused",
    "fetch_failed",
    "host_unavailable",
    "link_invalid",
    "links_truncated",
    "url_budget",
)
REASON_OF: Mapping[str, str | None] = MappingProxyType(
    {
        "item": None,
        "duplicate": "duplicate_content",
        "noindex": "noindex",
        "redirected": "redirected",
        "gone": "gone",
        "denied": "denied",
        "too_large": "too_large",
        "refused": "fetch_refused",
        "failed": "fetch_failed",
        "unavailable": "host_unavailable",
    }
)
DELETIONS = frozenset({"duplicate", "noindex", "redirected", "gone", "denied"})
GONE = frozenset({"noindex", "redirected", "gone"})
READABLE = frozenset({"item", "duplicate"})
FAILURES = frozenset({"failed", "unavailable"})
TOO_LARGE = "too_large"
# The reasons of ``FetchRefused`` that can only follow a redirect of the page itself.
AFTER_REDIRECT = frozenset(
    {"redirect_limit", "redirect_loop", "redirect_downgrade", "redirect_url"}
)
HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_KNOWN_DIRECTIVES_WITH_VALUE = frozenset(
    {"unavailable_after", "max-snippet", "max-image-preview", "max-video-preview"}
)
_AGENT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_TRIM = " \t\n\r\x0c"


class CrawlIncomplete(connector_api.ConnectorError):
    """The pass met a transient failure, so it observed no deletion (decision 7)."""

    def __init__(self) -> None:
        super().__init__("the crawl pass could not see the whole site")


class PageUnavailable(connector_api.ConnectorError):
    """The page could not be read now (refused, failed, or its robots.txt is unknown)."""

    def __init__(self) -> None:
        super().__init__("the page is not available now")


@dataclass(frozen=True)
class PageOutcome:
    """One step of a pass: the popped URL, its depth and outcome, when it was observed, and for an
    ``item`` its revision, cleaned title, media type and body (``too_large``: the marker
    revision). ``silent``: the source is full and does not hold the page, so nothing is reported or
    listed for it (``room``; M12-68). It has no revision and no body then."""

    url: WebUrl
    depth: int
    kind: str
    observed_at: datetime
    revision: str | None = None
    title: str | None = None
    media_type: str | None = None
    content: bytes | None = field(default=None, repr=False)
    silent: bool = False

    def __post_init__(self) -> None:
        if type(self.url) is not WebUrl or type(self.kind) is not str or self.kind not in OUTCOMES:
            raise connector_api.InvalidValue("not a page outcome")
        if type(self.observed_at) is not datetime or self.observed_at.tzinfo is None:
            raise connector_api.InvalidValue("observed_at must be an aware datetime")


def status_outcome(status: int) -> str | None:
    """The outcome of a final, not redirected status; ``None`` for 2xx (the body decides)."""
    if type(status) is not int:
        raise connector_api.InvalidValue("status must be an int")
    if 200 <= status < 300:
        return None
    if status in (404, 410):
        return "gone"
    if status in (401, 403):
        return "denied"
    return "failed"


def _is_agent(name: str) -> bool:
    return bool(name) and name not in _KNOWN_DIRECTIVES_WITH_VALUE and set(name) <= _AGENT_CHARS


def header_directives(values: tuple[str, ...], token: str) -> list[str]:
    """The ``X-Robots-Tag`` directives that apply to the crawler: those before any agent prefix
    and those after a ``<token>:`` prefix, up to the next prefix in the same value."""
    found: list[str] = []
    token = token.lower()
    for value in values:
        agent: str | None = None
        for part in value.split(","):
            directive = part.strip(_TRIM).lower()
            name, colon, rest = directive.partition(":")
            name = name.strip(_TRIM)
            if colon and _is_agent(name):
                agent = name
                directive = rest.strip(_TRIM)
            if agent is None or agent == token:
                found.append(directive)
    return found


def header_flags(values: tuple[str, ...], token: str) -> tuple[bool, bool]:
    """``(noindex, nofollow)`` from the ``X-Robots-Tag`` values."""
    return directive_flags(header_directives(values, token))
