"""Criterion 3 of M04-4: ``parse_web_config``, ``batch_pages`` and the unknown-key check.

Every host is under ``.test``; the canary is synthetic.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.web.config_policy import KEYS, CrawlConfig, WebConfigError
from brain.connectors.web.connector_config_policy import (
    CONNECTOR_KEYS,
    DEFAULT_BATCH_PAGES,
    MAX_BATCH_PAGES,
    UNKNOWN_SETTING,
    WebSettings,
    parse_web_config,
)
from brain.connectors.web.site_config_policy import SITE_KEYS, SiteConfig
from brain.core import connector_api

CANARY = "LEAK-CANARY-WEBKEY"
BASE: dict[str, Any] = {
    "seeds": [{"url": "https://site.test/"}],
    "include": [{"host": "site.test"}],
}
EVERY_KEY: dict[str, Any] = BASE | {
    "exclude": [{"host": "site.test", "path_prefix": "/private/"}],
    "max_depth": 3,
    "max_pages": 10,
    "max_query_variants": 5,
    "drop_query_params": [{"name": "session"}],
    "sort_query": True,
    "sitemaps": [{"url": "https://site.test/sitemap.xml"}],
    "use_robots_sitemaps": False,
    "max_sitemaps": 4,
    "min_delay_seconds": 0,
    "max_crawl_delay_seconds": 10,
    "batch_pages": 7,
}


def _texts(error: BaseException) -> list[str]:
    seen = [str(error), repr(error), repr(error.args)]
    for linked in (error.__cause__, error.__context__):
        if linked is not None:
            seen.extend(_texts(linked))
    return seen


def test_the_three_key_tuples_share_no_key() -> None:
    every = KEYS + SITE_KEYS + CONNECTOR_KEYS
    assert len(set(every)) == len(every)
    assert CONNECTOR_KEYS == ("batch_pages",)


def test_every_key_of_the_three_tuples_is_accepted() -> None:
    assert set(EVERY_KEY) == set(KEYS + SITE_KEYS + CONNECTOR_KEYS)
    settings = parse_web_config(EVERY_KEY)
    assert type(settings) is WebSettings
    assert type(settings.crawl) is CrawlConfig
    assert type(settings.site) is SiteConfig
    assert settings.batch_pages == 7
    assert settings.crawl.max_pages == 10
    assert settings.site.max_sitemaps == 4


def test_settings_are_frozen_and_exact() -> None:
    settings = parse_web_config(BASE)
    with pytest.raises(AttributeError):
        settings.batch_pages = 3  # type: ignore[misc]
    with pytest.raises(connector_api.InvalidValue):
        WebSettings(settings.crawl, settings.site, True)
    with pytest.raises(connector_api.InvalidValue):
        WebSettings(settings.crawl, settings.site, 0)
    assert parse_web_config(BASE) == settings


@pytest.mark.parametrize("value", [1, 2, 50, 999, MAX_BATCH_PAGES])
def test_batch_pages_valid(value: int) -> None:
    assert parse_web_config(BASE | {"batch_pages": value}).batch_pages == value


def test_batch_pages_default() -> None:
    assert parse_web_config(BASE).batch_pages == DEFAULT_BATCH_PAGES == 50
    assert MAX_BATCH_PAGES == 1000


@pytest.mark.parametrize("value", [True, False, 0, -1, 1001, 1.0, "5", None, [5]])
def test_batch_pages_refused(value: object) -> None:
    with pytest.raises(WebConfigError) as caught:
        parse_web_config(BASE | {"batch_pages": value})
    assert str(caught.value) == "web setting 'batch_pages' is invalid"


@pytest.mark.parametrize(
    "key", ["unknown", "password_ref", "token_ref", "batch_päges", "Seeds", "", 7, None]
)
def test_unknown_top_level_keys_are_refused(key: object) -> None:
    with pytest.raises(WebConfigError) as caught:
        parse_web_config(BASE | {key: 1})
    assert str(caught.value) == UNKNOWN_SETTING == "web configuration has an unknown setting"


@pytest.mark.parametrize("config", [None, [], "seeds", 5, (("seeds", []),)])
def test_a_non_mapping_is_refused(config: object) -> None:
    with pytest.raises(WebConfigError):
        parse_web_config(config)


def test_unknown_key_check_runs_before_the_crawl_settings() -> None:
    with pytest.raises(WebConfigError) as caught:
        parse_web_config({"surprise": 1})
    assert str(caught.value) == UNKNOWN_SETTING


@pytest.mark.parametrize(
    "config",
    [
        BASE | {CANARY: 1},
        BASE | {CANARY.lower(): CANARY},
        BASE | {"unknown": CANARY},
        BASE | {"batch_pages": CANARY},
        BASE | {"max_pages": CANARY},
        BASE | {"seeds": [{"url": CANARY}]},
    ],
)
def test_the_canary_never_reaches_the_error(config: dict[str, Any]) -> None:
    with pytest.raises(WebConfigError) as caught:
        parse_web_config(config)
    for seen in _texts(caught.value):
        assert CANARY not in seen
        assert CANARY.lower() not in seen
