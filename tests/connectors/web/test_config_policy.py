"""Criterion 8: the crawl settings of a source."""

import copy
from types import MappingProxyType

import pytest

from brain.connectors.web.config_policy import CrawlConfig, WebConfigError, parse_config
from brain.connectors.web.query_policy import QueryRule, QueryRules
from brain.connectors.web.scope_policy import ScopeRule
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api
from brain.core.connector_source import frozen_copy

CANARY = "LEAK-CANARY-WEBCFG"
SEED = {"url": "https://site.test/guide/intro.html"}


def good(**extra: object) -> dict[str, object]:
    return {"seeds": [dict(SEED)], **extra}


def refused(config: object) -> str:
    with pytest.raises(WebConfigError) as caught:
        parse_config(config)
    return str(caught.value)


def test_defaults_and_derived_include() -> None:
    config = parse_config(good())
    assert isinstance(config, CrawlConfig)
    assert [seed.text for seed in config.seeds] == ["https://site.test/guide/intro.html"]
    assert config.scope.include == (ScopeRule("https", "site.test", False, None, "/guide/"),)
    assert config.scope.exclude == ()
    assert (config.max_depth, config.max_pages, config.max_query_variants) == (10, 10_000, 100)
    assert config.query == QueryRules()


def test_derived_include_per_seed_and_port() -> None:
    config = parse_config(
        {
            "seeds": [
                {"url": "https://site.test"},
                {"url": "HTTP://Site.test:8080/a/b/c"},
                {"url": "https://site.test/x"},
            ]
        }
    )
    assert config.scope.include == (
        ScopeRule("https", "site.test", False, None, "/"),
        ScopeRule("http", "site.test", False, 8080, "/a/b/"),
    )


def test_every_key_in_its_valid_form() -> None:
    config = parse_config(
        {
            "seeds": [{"url": "https://site.test/a/"}, {"url": "https://docs.site.test/"}],
            "include": [
                {"host": "site.test", "subdomains": True},
                {"scheme": "http", "host": "bücher.test", "port": 8080, "path_prefix": "/a/./b/"},
            ],
            "exclude": [{"path_prefix": "/private/"}, {"host": "x.site.test"}],
            "max_depth": 0,
            "max_pages": 1_000_000,
            "max_query_variants": 1,
            "drop_query_params": [{"name": "sessionid"}, {"prefix": "utm%5F"}],
            "sort_query": True,
            "ignored_top_level_key": {"anything": [1, 2]},
        }
    )
    assert config.scope.include == (
        ScopeRule(None, "site.test", True, None, "/"),
        ScopeRule("http", "xn--bcher-kva.test", False, 8080, "/a/b/"),
    )
    assert config.scope.exclude == (
        ScopeRule(None, None, False, None, "/private/"),
        ScopeRule(None, "x.site.test", False, None, "/"),
    )
    assert (config.max_depth, config.max_pages, config.max_query_variants) == (0, 1_000_000, 1)
    assert config.query == QueryRules(
        (QueryRule("name", "sessionid"), QueryRule("prefix", "utm_")), True
    )


def test_seeds_are_normalised_with_the_query_rules() -> None:
    config = parse_config(
        {
            "seeds": [{"url": "https://site.test/a?utm_x=1&b=2&a=1#f"}],
            "drop_query_params": [{"prefix": "utm_"}],
            "sort_query": True,
        }
    )
    assert config.seeds[0].text == "https://site.test/a?a=1&b=2"


def test_frozen_and_plain_configs_give_equal_results() -> None:
    plain = {
        "seeds": [{"url": "https://site.test/a/"}],
        "include": [{"host": "site.test", "path_prefix": "/a/"}],
        "exclude": [{"path_prefix": "/a/b/"}],
        "drop_query_params": [{"name": "s"}],
        "max_pages": 50,
    }
    frozen = frozen_copy(plain)
    assert isinstance(frozen, MappingProxyType)
    assert isinstance(frozen["seeds"], tuple)
    assert parse_config(frozen) == parse_config(plain)
    assert parse_config(MappingProxyType(plain)) == parse_config(plain)
    assert parse_config(copy.deepcopy(plain)) == parse_config(plain)


def mutate(path: tuple[object, ...], value: object) -> dict[str, object]:
    config: dict[str, object] = {
        "seeds": [{"url": "https://site.test/guide/"}],
        "include": [{"host": "site.test"}],
        "exclude": [{"path_prefix": "/x/"}],
        "drop_query_params": [{"name": "s"}],
    }
    node: object = config
    for key in path[:-1]:
        node = node[key]  # type: ignore[index]
    node[path[-1]] = value  # type: ignore[index]
    return config


class Text(str):
    pass


class Number(int):
    pass


REFUSED: dict[str, list[object]] = {
    "non-mapping": ["x", None, 3, [], [("seeds", [])]],
    "missing seeds": [{}],
    "seeds not list": [
        mutate(("seeds",), v) for v in ({}, "x", None, {"url": "https://site.test/"})
    ],
    "seeds count": [mutate(("seeds",), [])],
    "seeds 101": [
        mutate(("seeds",), [{"url": f"https://site.test/guide/{n}"} for n in range(101)])
    ],
    "seed not object": [mutate(("seeds", 0), v) for v in ("https://site.test/guide/", None, ["a"])],
    "seed unknown key": [mutate(("seeds", 0, "extra"), 1)],
    "seed no url": [mutate(("seeds", 0), {})],
    "seed bad url": [
        mutate(("seeds", 0, "url"), v)
        for v in (
            5,
            None,
            "/x",
            "ftp://site.test/",
            "",
            "https://u:p@site.test/",
            "https://127.1/guide/",
            Text("https://site.test/guide/"),
        )
    ],
    "seed duplicate": [
        mutate(
            ("seeds",),
            [{"url": "https://site.test/guide/"}, {"url": "HTTPS://SITE.TEST:443/guide/#x"}],
        )
    ],
    "seed out of scope": [
        mutate(("seeds", 0, "url"), "https://other.test/"),
        mutate(("seeds", 0, "url"), "https://site.test/x/y"),
    ],
    "include": [
        mutate(("include",), v)
        for v in ([], "x", None, {"host": "site.test"}, [{"host": "site.test"}] * 201)
    ],
    "include no host": [mutate(("include", 0), {"path_prefix": "/"}), mutate(("include", 0), {})],
    "include not object": [mutate(("include", 0), v) for v in ("site.test", 3, None)],
    "rule unknown key": [
        mutate(("include", 0, "extra"), 1),
        mutate(("include", 0, "Host"), "x.test"),
    ],
    "rule scheme": [
        mutate(("include", 0, "scheme"), v) for v in ("ftp", "HTTPS", "", None, 443, Text("https"))
    ],
    "rule host": [
        mutate(("include", 0, "host"), v)
        for v in (
            5,
            None,
            "",
            "a..test",
            "127.1",
            "site.test:8080",
            "https://site.test",
            "[v1.x]",
            Text("site.test"),
        )
    ],
    "rule subdomains": [mutate(("include", 0, "subdomains"), v) for v in (1, "true", None, 0)],
    "rule subdomains ip": [
        {
            **mutate(("include",), [{"host": "192.0.2.10", "subdomains": True}]),
            "seeds": [{"url": "http://192.0.2.10/"}],
        },
        mutate(("include",), [{"host": "[2001:db8::1]", "subdomains": True}]),
        mutate(("include",), [{"host": "single", "subdomains": True}]),
    ],
    "rule port": [
        mutate(("include", 0, "port"), v)
        for v in (0, 65536, -1, True, "443", 443.0, None, Number(443))
    ],
    "rule path_prefix": [
        mutate(("include", 0, "path_prefix"), v)
        for v in ("guide/", "", 5, None, "https://site.test/")
    ],
    "exclude": [
        mutate(("exclude",), v)
        for v in ("x", None, {"path_prefix": "/"}, [{"path_prefix": "/x/"}] * 201)
    ],
    "exclude empty rule": [
        mutate(("exclude", 0), {}),
        mutate(("exclude", 0), {"scheme": "http"}),
        mutate(("exclude", 0), {"port": 80}),
        mutate(("exclude", 0), {"subdomains": True}),
    ],
    "max_depth": [mutate(("max_depth",), v) for v in (-1, 51, True, 1.0, "10", None, Number(5))],
    "max_pages": [mutate(("max_pages",), v) for v in (0, 1_000_001, True, False, 10.0, "5", None)],
    "max_query_variants": [
        mutate(("max_query_variants",), v) for v in (0, 10_001, True, 1.5, None)
    ],
    "drop_query_params": [
        mutate(("drop_query_params",), v) for v in ("x", None, {"name": "a"}, [{"name": "a"}] * 101)
    ],
    "drop entry": [
        mutate(("drop_query_params",), [v])
        for v in (
            {},
            {"name": "a", "prefix": "b"},
            {"other": "a"},
            {"name": ""},
            {"name": "a" * 201},
            {"name": 5},
            {"name": "a&b"},
            {"name": "a=b"},
            {"name": "a#b"},
            {"name": "a b"},
            {"name": "ä"},
            {"name": "a\x00"},
            {"prefix": None},
            "name",
            Text("x"),
            {"name": Text("a")},
        )
    ],
    "sort_query": [mutate(("sort_query",), v) for v in (1, "true", None, 0)],
}

CASES = [(name, config) for name, configs in REFUSED.items() for config in configs]


@pytest.mark.parametrize(
    ("name", "config"), CASES, ids=[f"{n}-{i}" for i, (n, _) in enumerate(CASES)]
)
def test_refused_forms(name: str, config: object) -> None:
    message = refused(config)
    assert message.startswith("web setting") or message == "web settings are invalid"
    assert "site.test" not in message


def test_error_texts_name_the_setting_and_the_entry_only() -> None:
    assert (
        refused(mutate(("include", 0, "host"), "a..test"))
        == "web setting 'include' entry 1 is invalid"
    )
    config = {
        "seeds": [{"url": "https://site.test/guide/"}],
        "include": [{"host": "site.test"}, {"host": "site.test"}, {"host": "bad..test"}],
    }
    assert refused(config) == "web setting 'include' entry 3 is invalid"
    assert refused(mutate(("max_pages",), 0)) == "web setting 'max_pages' is invalid"
    assert refused(mutate(("seeds",), [])) == "web setting 'seeds' is invalid"
    assert refused({}) == "web setting 'seeds' is invalid"
    assert refused("x") == "web settings are invalid"
    assert refused(mutate(("sort_query",), 1)) == "web setting 'sort_query' is invalid"
    assert refused(mutate(("drop_query_params",), [{"name": "a"}, {}])) == (
        "web setting 'drop_query_params' entry 2 is invalid"
    )
    assert refused(mutate(("exclude", 0, "port"), 0)) == "web setting 'exclude' entry 1 is invalid"
    assert refused(mutate(("seeds", 0, "url"), "ftp://site.test/")) == (
        "web setting 'seeds' entry 1 is invalid"
    )


@pytest.mark.parametrize("port", ["", ":8088"])
@pytest.mark.parametrize("rule", [{"path_prefix": "/guide/"}, {"host": "site.test"}])
def test_a_seed_that_an_exclude_rule_covers_is_refused(rule: dict[str, object], port: str) -> None:
    """Criterion 5 of M12-47: on a port of its own as on the default port."""
    seeds = [{"url": "https://other.test/"}, {"url": f"https://site.test{port}/guide/"}]
    config: dict[str, object] = {"seeds": seeds, "exclude": [rule]}
    assert refused(config) == "web setting 'seeds' entry 2 is invalid"
    parse_config(config | {"exclude": [rule | {"port": 9099}]})


def test_a_bool_is_not_an_int() -> None:
    for key in ("max_depth", "max_pages", "max_query_variants"):
        assert refused(good(**{key: True})) == f"web setting '{key}' is invalid"
    assert refused(good(include=[{"host": "site.test", "port": True}])).startswith(
        "web setting 'include'"
    )


@pytest.mark.parametrize("where", ["seed", "host", "path_prefix", "param"])
def test_canary_is_never_in_an_error(where: str) -> None:
    bad = {
        "seed": mutate(("seeds", 0, "url"), f"ftp://{CANARY}.test/"),
        "host": mutate(("include", 0, "host"), f"{CANARY}..test"),
        "path_prefix": mutate(("include", 0, "path_prefix"), f"{CANARY}/"),
        "param": mutate(("drop_query_params", 0, "name"), CANARY + "&"),
    }[where]
    with pytest.raises(WebConfigError) as caught:
        parse_config(bad)
    seen: list[BaseException | None] = [
        caught.value,
        caught.value.__cause__,
        caught.value.__context__,
    ]
    for error in seen:
        if error is not None:
            assert CANARY not in str(error)
            assert CANARY not in repr(error)
            assert CANARY not in repr(error.args)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_error_is_a_connector_error_with_a_fixed_table() -> None:
    assert issubclass(WebConfigError, connector_api.ConnectorError)
    # Texts come from the key names only: the set of possible texts is finite and value free.
    texts = set()
    for _, config in CASES:
        texts.add(refused(config))
    assert all(text.startswith("web setting") for text in texts)
    assert len(texts) < 40


def test_crawl_config_is_a_frozen_exact_value() -> None:
    config = parse_config(good())
    with pytest.raises(AttributeError):
        config.max_pages = 1  # type: ignore[misc]
    assert all(type(seed) is WebUrl for seed in config.seeds)
    seed = normalise("https://site.test/")
    assert isinstance(seed, WebUrl)
    with pytest.raises(connector_api.InvalidValue):
        CrawlConfig([seed], config.scope)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        CrawlConfig((seed,), config.scope, max_pages=True)
