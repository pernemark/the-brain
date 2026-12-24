"""Criterion 10: the politeness and sitemap settings."""

import math
from types import MappingProxyType

import pytest

from brain.connectors.web import site_config_policy
from brain.connectors.web.config_policy import KEYS, WebConfigError
from brain.connectors.web.site_config_policy import SITE_KEYS, SiteConfig, parse_site_config

from .site_support import SITE, crawl_config, url

CRAWL = crawl_config()


def refused(config: object, message: str, crawl: object = CRAWL) -> None:
    with pytest.raises(WebConfigError) as info:
        parse_site_config(config, crawl)  # type: ignore[arg-type]
    assert str(info.value) == message
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_defaults() -> None:
    assert parse_site_config({}, CRAWL) == SiteConfig((), True, 50, 1.0, 30.0)
    assert parse_site_config({"unknown": 1, "seeds": []}, CRAWL) == SiteConfig()


def test_keys_do_not_overlap() -> None:
    assert not set(SITE_KEYS) & set(KEYS)
    assert SITE_KEYS == (
        "sitemaps",
        "use_robots_sitemaps",
        "max_sitemaps",
        "min_delay_seconds",
        "max_crawl_delay_seconds",
    )


def test_every_key_valid() -> None:
    config = parse_site_config(
        {
            "sitemaps": [{"url": f"{SITE}/sitemap.xml"}, {"url": f"{SITE}/other/map.txt#x"}],
            "use_robots_sitemaps": False,
            "max_sitemaps": 0,
            "min_delay_seconds": 0.5,
            "max_crawl_delay_seconds": 300,
        },
        CRAWL,
    )
    assert config == SiteConfig(
        (url(f"{SITE}/sitemap.xml"), url(f"{SITE}/other/map.txt")), False, 0, 0.5, 300.0
    )
    assert type(config.max_crawl_delay_seconds) is float


@pytest.mark.parametrize("value", [0, 0.0, -0.0, 60, 60.0, 1])
def test_min_delay_accepted(value: float) -> None:
    assert parse_site_config({"min_delay_seconds": value}, CRAWL).min_delay_seconds == float(value)


@pytest.mark.parametrize(
    "value", [-1, -0.001, 60.001, 61, math.nan, math.inf, -math.inf, True, False, "1", None, [1]]
)
def test_min_delay_refused(value: object) -> None:
    refused({"min_delay_seconds": value}, "web setting 'min_delay_seconds' is invalid")


@pytest.mark.parametrize("value", [0, 30, 300, 300.0, 0.5])
def test_max_crawl_delay_accepted(value: float) -> None:
    assert parse_site_config({"max_crawl_delay_seconds": value}, CRAWL)


@pytest.mark.parametrize("value", [-1, 301, 300.5, math.nan, math.inf, True, "5"])
def test_max_crawl_delay_refused(value: object) -> None:
    refused({"max_crawl_delay_seconds": value}, "web setting 'max_crawl_delay_seconds' is invalid")


@pytest.mark.parametrize("value", [0, 1, 50, 1000])
def test_max_sitemaps_accepted(value: int) -> None:
    assert parse_site_config({"max_sitemaps": value}, CRAWL).max_sitemaps == value


@pytest.mark.parametrize("value", [-1, 1001, True, False, 1.0, "5", None])
def test_max_sitemaps_refused(value: object) -> None:
    refused({"max_sitemaps": value}, "web setting 'max_sitemaps' is invalid")


@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_use_robots_sitemaps_must_be_a_bool(value: object) -> None:
    refused({"use_robots_sitemaps": value}, "web setting 'use_robots_sitemaps' is invalid")


@pytest.mark.parametrize(
    "value",
    [
        "x",
        {"url": f"{SITE}/s.xml"},
        [f"{SITE}/s.xml"],
        [{"url": f"{SITE}/s.xml", "extra": 1}],
        [{}],
        [{"url": 3}],
        [{"url": "/relative.xml"}],
        [{"url": "ftp://site.test/s.xml"}],
        [{"url": ""}],
        [{"url": f"{SITE}/ok.xml"}, {"url": "https://other.test/s.xml"}],
        [{"url": "https://site.test:8443/s.xml"}],
        [{"url": "https://user:pw@site.test/s.xml"}],
    ],
)
def test_sitemaps_refused(value: object) -> None:
    with pytest.raises(WebConfigError) as info:
        parse_site_config({"sitemaps": value}, CRAWL)
    assert str(info.value).startswith("web setting 'sitemaps'")


def test_the_position_of_a_bad_sitemap_entry_is_named() -> None:
    refused(
        {"sitemaps": [{"url": f"{SITE}/ok.xml"}, {"url": "https://other.test/s.xml"}]},
        "web setting 'sitemaps' entry 2 is invalid",
    )


def test_at_most_100_sitemaps() -> None:
    many = [{"url": f"{SITE}/s{n}.xml"} for n in range(100)]
    assert len(parse_site_config({"sitemaps": many}, CRAWL).sitemaps) == 100
    refused({"sitemaps": [*many, {"url": f"{SITE}/s100.xml"}]}, "web setting 'sitemaps' is invalid")


def test_a_sitemap_outside_the_include_rules_or_inside_an_exclude_rule_is_refused() -> None:
    crawl = crawl_config(
        seeds=[{"url": f"{SITE}/docs/"}],
        include=[{"host": "site.test", "path_prefix": "/docs/"}],
        exclude=[{"path_prefix": "/docs/secret/"}],
    )
    assert parse_site_config(
        {"sitemaps": [{"url": f"{SITE}/sitemap.xml"}]}, crawl
    )  # path prefix plays no part
    refused(
        {"sitemaps": [{"url": f"{SITE}/docs/secret/s.xml"}]},
        "web setting 'sitemaps' entry 1 is invalid",
        crawl,
    )
    refused(
        {"sitemaps": [{"url": "https://elsewhere.test/s.xml"}]},
        "web setting 'sitemaps' entry 1 is invalid",
        crawl,
    )


def test_a_sitemap_that_an_exclude_rule_covers_on_a_port_of_its_own_is_refused() -> None:
    """Decision 4 of M12-47: an exclude rule without a port covers it, one for another port does
    not."""
    base = "http://site.test:8088"
    config = {"sitemaps": [{"url": f"{base}/private/s.xml"}]}
    seeds = [{"url": f"{base}/"}]
    include = [{"host": "site.test", "port": 8088}]
    rule: dict[str, object] = {"path_prefix": "/private/"}
    for exclude in (rule, rule | {"port": 8088}):
        crawl = crawl_config(seeds=seeds, include=include, exclude=[exclude])
        refused(config, "web setting 'sitemaps' entry 1 is invalid", crawl)
    for port in (80, 9099):
        crawl = crawl_config(seeds=seeds, include=include, exclude=[rule | {"port": port}])
        assert parse_site_config(config, crawl).sitemaps == (url(f"{base}/private/s.xml"),)


def test_subdomain_rules_cover_sitemap_hosts() -> None:
    crawl = crawl_config(include=[{"host": "site.test", "subdomains": True}])
    assert parse_site_config({"sitemaps": [{"url": "https://cdn.site.test/s.xml"}]}, crawl)
    assert not site_config_policy.location_in_scope(crawl.scope, url("https://evilsite.test/s.xml"))


def test_frozen_configuration_is_read() -> None:
    frozen = MappingProxyType({"sitemaps": ({"url": f"{SITE}/s.xml"},), "max_sitemaps": 3})
    inner = MappingProxyType({"url": f"{SITE}/s.xml"})
    assert parse_site_config(frozen, CRAWL).max_sitemaps == 3
    assert parse_site_config({"sitemaps": (inner,)}, CRAWL).sitemaps == (url(f"{SITE}/s.xml"),)


@pytest.mark.parametrize("config", [None, [], "x", 3, [("sitemaps", [])]])
def test_the_configuration_must_be_a_mapping(config: object) -> None:
    refused(config, "web settings are invalid")


def test_the_canary_is_not_in_the_error() -> None:
    canary = "LEAK-CANARY-WEBSITE"
    for config in (
        {"sitemaps": [{"url": f"https://other.test/{canary}.xml"}]},
        {"sitemaps": [{"url": f"{SITE}/{canary}.xml", "extra": canary}]},
        {"max_sitemaps": canary},
    ):
        with pytest.raises(WebConfigError) as info:
            parse_site_config(config, CRAWL)
        error = info.value
        assert canary not in str(error) + repr(error) + repr(error.args)
        assert error.__cause__ is None
        assert error.__context__ is None
