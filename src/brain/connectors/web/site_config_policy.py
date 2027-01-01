"""The politeness and sitemap settings of a web source (pure; criterion 10 of M04-3).

``parse_site_config`` reads these top-level keys, ``SITE_KEYS``, and ignores every other one, as
``config_policy`` does (the item that owns the whole web configuration checks for unknown keys):

``sitemaps`` (0 to 100 objects ``{"url": ...}``, each a location that passes
``location_in_scope``), ``use_robots_sitemaps`` (``bool``, default true), ``max_sitemaps`` (``int``
0 to 1000, default 50), ``min_delay_seconds`` (``int`` or ``float``, 0 to 60, default 1) and
``max_crawl_delay_seconds`` (the same type rule, 0 to 300, default 30).

Types are exact (a ``bool`` is not a number). A refused setting raises ``WebConfigError`` whose text
names the setting and the 1-based position of the entry, never a value, and is raised outside any
``except`` block so no exception context carries a value.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from brain.connectors.web import url_policy
from brain.connectors.web.config_policy import CrawlConfig, WebConfigError
from brain.connectors.web.scope_policy import Scope, ScopeRule
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

SITE_KEYS = (
    "sitemaps",
    "use_robots_sitemaps",
    "max_sitemaps",
    "min_delay_seconds",
    "max_crawl_delay_seconds",
)
DEFAULT_MAX_SITEMAPS = 50
DEFAULT_MIN_DELAY_SECONDS = 1.0
DEFAULT_MAX_CRAWL_DELAY_SECONDS = 30.0


@dataclass(frozen=True)
class SiteConfig:
    """The parsed settings (exact types, frozen)."""

    sitemaps: tuple[WebUrl, ...] = ()
    use_robots_sitemaps: bool = True
    max_sitemaps: int = DEFAULT_MAX_SITEMAPS
    min_delay_seconds: float = DEFAULT_MIN_DELAY_SECONDS
    max_crawl_delay_seconds: float = DEFAULT_MAX_CRAWL_DELAY_SECONDS

    def __post_init__(self) -> None:
        ok = (
            type(self.sitemaps) is tuple
            and all(type(url) is WebUrl for url in self.sitemaps)
            and type(self.use_robots_sitemaps) is bool
            and type(self.max_sitemaps) is int
            and type(self.min_delay_seconds) is float
            and type(self.max_crawl_delay_seconds) is float
        )
        if not ok:
            raise connector_api.InvalidValue("not a site configuration")


class _Bad(Exception):
    def __init__(self, key: str, position: int | None = None) -> None:
        super().__init__()
        self.key = key
        self.position = position


def location_in_scope(scope: Scope, url: WebUrl) -> bool:
    """Whether ``url`` is on the origin of an include rule (scheme, host, port; the rule's
    ``path_prefix`` plays no part) and no exclude rule matches it. A sitemap never widens scope."""
    origins = tuple(
        ScopeRule(rule.scheme, rule.host, rule.subdomains, rule.port, "/") for rule in scope.include
    )
    return Scope(origins, scope.exclude).check(url) is None


def _message(key: str, position: int | None) -> str:
    if position is None:
        return f"web setting '{key}' is invalid"
    return f"web setting '{key}' entry {position} is invalid"


def _number(settings: Mapping[object, object], key: str, default: float, high: int) -> float:
    if key not in settings:
        return default
    value = settings[key]
    if type(value) not in (int, float) or not isinstance(value, int | float):
        raise _Bad(key)
    if not math.isfinite(value) or not 0 <= value <= high:
        raise _Bad(key)
    return float(value) + 0.0


def _sitemaps(settings: Mapping[object, object], crawl: CrawlConfig) -> tuple[WebUrl, ...]:
    value = settings.get("sitemaps", ())
    if type(value) not in (list, tuple) or not isinstance(value, list | tuple):
        raise _Bad("sitemaps")
    if len(value) > 100:
        raise _Bad("sitemaps")
    found: list[WebUrl] = []
    for position, entry in enumerate(value, 1):
        if type(entry) not in (dict, MappingProxyType) or not isinstance(entry, Mapping):
            raise _Bad("sitemaps", position)
        text = entry.get("url")
        if set(entry) != {"url"} or type(text) is not str:
            raise _Bad("sitemaps", position)
        url = url_policy.normalise(text, query=crawl.query)
        if type(url) is not WebUrl or not location_in_scope(crawl.scope, url):
            raise _Bad("sitemaps", position)
        found.append(url)
    return tuple(found)


def _parse(config: object, crawl: CrawlConfig) -> SiteConfig:
    if type(config) not in (dict, MappingProxyType) or not isinstance(config, Mapping):
        raise _Bad("")
    settings: Mapping[object, object] = config
    sitemaps = _sitemaps(settings, crawl)
    robots = settings.get("use_robots_sitemaps", True)
    count = settings.get("max_sitemaps", DEFAULT_MAX_SITEMAPS)
    if type(robots) is not bool:
        raise _Bad("use_robots_sitemaps")
    if type(count) is not int or not 0 <= count <= 1000:
        raise _Bad("max_sitemaps")
    return SiteConfig(
        sitemaps,
        robots,
        count,
        _number(settings, "min_delay_seconds", DEFAULT_MIN_DELAY_SECONDS, 60),
        _number(settings, "max_crawl_delay_seconds", DEFAULT_MAX_CRAWL_DELAY_SECONDS, 300),
    )


def parse_site_config(config: object, crawl: CrawlConfig) -> SiteConfig:
    """The site settings of ``Source.config``, or a ``WebConfigError`` with fixed text."""
    if type(crawl) is not CrawlConfig:
        raise connector_api.InvalidValue("crawl must be a CrawlConfig")
    try:
        return _parse(config, crawl)
    except _Bad as bad:
        failure = bad
    name = failure.key if failure.key in SITE_KEYS else ""
    if name == "":
        raise WebConfigError("web settings are invalid") from None
    raise WebConfigError(_message(name, failure.position), name) from None
