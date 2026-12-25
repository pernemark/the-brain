"""One page request and what it means (criterion 6 of M04-4); the site a pass or a call reads.

``open_site`` wires, in this order, the ``PoliteFetcher`` (whose crawl delay asks the ``SiteRules``
built next, bound late) and the ``SiteRules`` of one pass or one ``fetch``/``permissions`` call.
``read_page`` makes a request through ``PoliteFetcher.get`` (the only way to the network here)
and classifies the answer by ``page_policy``: a too large, refused or failed request, a host
given up, a redirect, a gone or denied page, a ``noindex`` page, or a readable item with the facts
of its HTML. ``ResponseTooLarge`` is caught before ``FetchFailed`` (it is a subclass); every other
exception, ``CancelledError`` included, propagates unchanged. An answer that came by a redirect is
the page itself only when its address has the page's normal form and no dot segment, plain or
escaped: a server can take ``/docs//%2e%2e/private/a`` for ``/private/a`` (M12-59 decision 2).
A request that was refused or too large does not always say whether that was the page or the target
of its redirect. The page is then asked once more without following redirects: if it answers with
one, it is ``redirected``, since it no longer gives its content itself (M12-48).
``observed_at`` is the injected wall clock when the response or the error arrived. ``outcome_of`` is
the outcome of a pass that a read gives, and ``raise_for`` the error of one that gives neither
content nor evidence.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import NoReturn

from brain.connectors.web import (
    html_policy,
    identity_policy,
    page_policy,
    path_policy,
    reference_policy,
    robots_policy,
    title_policy,
    url_policy,
)
from brain.connectors.web.connector_config_policy import WebSettings
from brain.connectors.web.html_policy import PageFacts
from brain.connectors.web.page_policy import TOO_LARGE, PageOutcome, PageUnavailable
from brain.connectors.web.polite_fetch import HostUnavailable, PoliteFetcher
from brain.connectors.web.site_rules import SiteRules
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api


@dataclass(frozen=True)
class Clocks:
    """The injected monotonic clock, sleep and wall clock of a pass."""

    clock: Callable[[], float]
    sleep: Callable[[float], Awaitable[None]]
    wall_clock: Callable[[], datetime]


@dataclass(frozen=True)
class Site:
    """The polite fetcher and the robots rules of one pass or call, and the crawler's token."""

    polite: PoliteFetcher
    rules: SiteRules
    token: str


def open_site(source: connector_api.Source, settings: WebSettings, clocks: Clocks) -> Site:
    """A new ``PoliteFetcher`` and ``SiteRules`` for ``source``, the fetcher's crawl delay bound
    late to the rules (``SiteRules`` takes the fetcher)."""
    polite = PoliteFetcher(
        source,
        settings.site,
        crawl_delay=lambda host: rules.crawl_delay(host),
        clock=clocks.clock,
        sleep=clocks.sleep,
        wall_clock=clocks.wall_clock,
    )
    rules = SiteRules(source, settings.crawl, settings.site, polite, wall_clock=clocks.wall_clock)
    return Site(polite, rules, robots_policy.product_token(polite.user_agent))


@dataclass(frozen=True)
class PageRead:
    """The outcome of one read. ``final`` is the normalised final URL of a redirect (``None``
    when it is not a web URL; the page's own when only its spelling leads elsewhere). ``behind`` is
    ``refused`` or ``too_large`` when that is what became of the target of a ``redirected`` page:
    it is not known then, or not to be named, so ``final`` is ``None``. ``response`` and ``facts``
    are set for ``item`` only."""

    kind: str
    observed_at: datetime
    final: WebUrl | None = None
    response: connector_api.HttpResponse | None = field(default=None, repr=False)
    facts: PageFacts | None = field(default=None, repr=False)
    nofollow: bool = False
    behind: str | None = None


def _has_dot_segment(address: str) -> bool:
    """Whether the path of an address, as it was sent, has a dot segment, plain or escaped."""
    reference = reference_policy.split_reference(address)
    return reference is None or path_policy.has_dot_segment(reference.path)


async def _cut_short(
    site: Site, url: WebUrl, max_bytes: int, clocks: Clocks, kind: str, reason: str
) -> PageRead:
    """What a request means that ended in ``kind``, ``refused`` or ``too_large``. Unless ``reason``
    says that the page redirected, it is asked once more, and only a redirect counts: with every
    other answer or error the first request stays what was seen (M12-48 decision 2)."""
    seen = PageRead(kind, clocks.wall_clock())
    if reason not in page_policy.AFTER_REDIRECT:
        try:
            await site.polite.get(url, max_bytes=max_bytes, max_redirects=0)
        except connector_api.FetchRefused as refusal:
            if refusal.reason != "redirect_limit":  # with 0, the answer to the first redirect
                return seen
        except (connector_api.FetchFailed, HostUnavailable):
            return seen
        else:
            return seen
    return PageRead("redirected", clocks.wall_clock(), behind=kind)


async def read_page(
    site: Site, settings: WebSettings, url: WebUrl, max_bytes: int, clocks: Clocks
) -> PageRead:
    """One GET of ``url``, or two, and its outcome (see the module docstring)."""
    try:
        response = await site.polite.get(url, max_bytes=max_bytes)
    except connector_api.ResponseTooLarge as error:
        return await _cut_short(site, url, max_bytes, clocks, "too_large", error.reason)
    except connector_api.FetchRefused as error:
        return await _cut_short(site, url, max_bytes, clocks, "refused", error.reason)
    except connector_api.FetchFailed:
        return PageRead("failed", clocks.wall_clock())
    except HostUnavailable:
        return PageRead("unavailable", clocks.wall_clock())
    observed_at = clocks.wall_clock()
    final = url_policy.normalise(response.url, query=settings.crawl.query)
    if type(final) is not WebUrl:
        return PageRead("redirected", observed_at)
    if final.text != url.text or _has_dot_segment(response.url):
        return PageRead("redirected", observed_at, final)
    kind = page_policy.status_outcome(response.status)
    if kind is not None:
        return PageRead(kind, observed_at)
    noindex, nofollow = page_policy.header_flags(response.header_values("x-robots-tag"), site.token)
    facts = None
    if response.media_type in page_policy.HTML_TYPES:
        facts = html_policy.parse_page(response.content, response.charset, site.token)
        noindex = noindex or facts.noindex
        nofollow = nofollow or facts.nofollow
    if noindex:
        return PageRead("noindex", observed_at)
    return PageRead("item", observed_at, None, response, facts, nofollow)


def title_of(read: PageRead) -> str | None:
    """The cleaned title of a readable page."""
    title = None if read.facts is None else read.facts.title
    return None if title is None else title_policy.clean_title(title)


def revision_of(read: PageRead) -> str | None:
    """The revision of a readable page's body."""
    if read.kind != "item" or read.response is None:
        return None
    return identity_policy.revision_of(read.response.content)


def outcome_of(
    url: WebUrl, depth: int, read: PageRead, revision: str | None, *, first: bool
) -> PageOutcome:
    """What ``read`` means; ``first``: no other URL of the run holds the same content first."""
    if read.kind == "too_large":
        return PageOutcome(url, depth, "too_large", read.observed_at, TOO_LARGE)
    response = read.response
    if revision is None or response is None:
        return PageOutcome(url, depth, read.kind, read.observed_at)
    if not first:
        return PageOutcome(url, depth, "duplicate", read.observed_at, revision)
    media_type = response.media_type or "application/octet-stream"
    return PageOutcome(
        url, depth, "item", read.observed_at, revision, title_of(read), media_type, response.content
    )


def raise_for(kind: str, *, fetching: bool) -> NoReturn:
    """The error of an outcome that gives neither content nor evidence."""
    if kind in page_policy.GONE:
        raise connector_api.ItemGone("the page is gone")
    if kind == "denied":
        raise connector_api.ItemDenied("the page is denied to anonymous readers")
    if not fetching:
        raise connector_api.PermissionUnknown("the page's permission evidence is unknown")
    if kind == "too_large":
        raise connector_api.ItemTooLarge("the page is larger than the item size limit")
    if kind == "unavailable":
        raise HostUnavailable
    raise PageUnavailable
