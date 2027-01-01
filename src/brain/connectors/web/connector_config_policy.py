"""The whole configuration of a web source: the unknown-key check and ``batch_pages`` (pure).

``parse_web_config(config)`` refuses a top-level key outside ``config_policy.KEYS``,
``site_config_policy.SITE_KEYS`` and ``CONNECTOR_KEYS`` (the three tuples share no key), then parses
the crawl settings, the site settings and this module's own setting:

``batch_pages`` (exactly ``int``, never ``bool``, 1 to 1000, default 50) bounds the frontier pops
of one ``changes`` call. The operator keeps it at or below the engine's ``BRAIN_SYNC_BATCH_SIZE``.

Every error is a ``config_policy.WebConfigError`` with fixed text: never a key, never a value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from brain.connectors.web.config_policy import KEYS, CrawlConfig, WebConfigError, parse_config
from brain.connectors.web.site_config_policy import SITE_KEYS, SiteConfig, parse_site_config
from brain.core import connector_api

CONNECTOR_KEYS = ("batch_pages",)
DEFAULT_BATCH_PAGES = 50
MAX_BATCH_PAGES = 1000
_KNOWN = frozenset(KEYS + SITE_KEYS + CONNECTOR_KEYS)
UNKNOWN_SETTING = "web configuration has an unknown setting"


@dataclass(frozen=True)
class WebSettings:
    """The parsed settings of one web source (exact types, frozen)."""

    crawl: CrawlConfig
    site: SiteConfig
    batch_pages: int = DEFAULT_BATCH_PAGES

    def __post_init__(self) -> None:
        ok = (
            type(self.crawl) is CrawlConfig
            and type(self.site) is SiteConfig
            and type(self.batch_pages) is int
            and 1 <= self.batch_pages <= MAX_BATCH_PAGES
        )
        if not ok:
            raise connector_api.InvalidValue("not web settings")


def _unknown(settings: Mapping[object, object]) -> bool:
    return any(type(key) is not str or key not in _KNOWN for key in settings)


def parse_web_config(config: object) -> WebSettings:
    """The settings of ``Source.config``, or a ``WebConfigError`` with fixed text."""
    if type(config) not in (dict, MappingProxyType) or not isinstance(config, Mapping):
        raise WebConfigError("web settings are invalid")
    settings: Mapping[object, object] = config
    if _unknown(settings):
        raise WebConfigError(UNKNOWN_SETTING)
    crawl = parse_config(settings)
    site = parse_site_config(settings, crawl)
    batch = settings.get("batch_pages", DEFAULT_BATCH_PAGES)
    if type(batch) is not int or not 1 <= batch <= MAX_BATCH_PAGES:
        raise WebConfigError("web setting 'batch_pages' is invalid", "batch_pages")
    return WebSettings(crawl, site, batch)
