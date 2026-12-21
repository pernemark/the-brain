"""Criterion 9: the scope decision (table C)."""

import pytest

from brain.connectors.web.config_policy import parse_config, parse_rules
from brain.connectors.web.scope_policy import Scope, ScopeRule
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api


def url(raw: str) -> WebUrl:
    result = normalise(raw)
    assert isinstance(result, WebUrl), raw[:80]
    return result


def scope_of(
    include: list[dict[str, object]], exclude: list[dict[str, object]] | None = None
) -> Scope:
    return parse_rules(include, exclude or [])


def derived(seed: str) -> Scope:
    return parse_config({"seeds": [{"url": seed}]}).scope


DERIVED = "https://site.test/guide/intro.html"
HOST: dict[str, object] = {"host": "site.test"}

TABLE_C: list[tuple[str, list[object], str, str | None]] = [
    (DERIVED, [], "https://site.test/guide/x", None),
    (DERIVED, [], "https://site.test/guide/", None),
    (DERIVED, [], "https://site.test/guide", "out_of_scope"),
    (DERIVED, [], "https://site.test/guidelines", "out_of_scope"),
    (DERIVED, [], "http://site.test/guide/x", "out_of_scope"),
    (DERIVED, [], "https://site.test:8443/guide/x", "out_of_scope"),
    (DERIVED, [], "https://other.test/guide/x", "out_of_scope"),
    (DERIVED, [], "https://docs.site.test/guide/x", "out_of_scope"),
    (DERIVED, [], "https://site.test/guide/x?q=1", None),
]


@pytest.mark.parametrize(("seed", "_", "raw", "expected"), TABLE_C)
def test_table_c_derived(seed: str, _: list[object], raw: str, expected: str | None) -> None:
    assert derived(seed).check(url(raw)) == expected


@pytest.mark.parametrize(
    ("include", "exclude", "raw", "expected"),
    [
        ([HOST], None, "http://site.test/x", None),
        ([HOST], None, "https://site.test/x", None),
        ([HOST], None, "https://site.test:8443/x", "out_of_scope"),
        ([HOST], None, "http://site.test:443/x", "out_of_scope"),
        ([{"host": "site.test", "port": 8080}], None, "http://site.test:8080/x", None),
        ([{"host": "site.test", "port": 8080}], None, "http://site.test/x", "out_of_scope"),
        ([{"host": "site.test", "port": 443}], None, "https://site.test/x", None),
        ([{"host": "site.test", "port": 443}], None, "http://site.test/x", "out_of_scope"),
        ([{"host": "site.test", "subdomains": True}], None, "https://docs.site.test/x", None),
        ([{"host": "site.test", "subdomains": True}], None, "https://a.b.site.test/x", None),
        ([{"host": "site.test", "subdomains": True}], None, "https://site.test/x", None),
        (
            [{"host": "site.test", "subdomains": True}],
            None,
            "https://evilsite.test/x",
            "out_of_scope",
        ),
        (
            [{"host": "site.test", "subdomains": True}],
            None,
            "https://site.test.evil.test/x",
            "out_of_scope",
        ),
        ([HOST], None, "https://docs.site.test/x", "out_of_scope"),
        ([HOST], None, "https://www.site.test/x", "out_of_scope"),
        ([{"host": "bücher.test"}], None, "https://xn--bcher-kva.test/", None),
        ([{"host": "XN--BCHER-KVA.test."}], None, "https://xn--bcher-kva.test/", None),
        ([HOST], [{"path_prefix": "/private/"}], "https://site.test/private/a", "excluded"),
        ([HOST], [{"path_prefix": "/private/"}], "https://site.test/private", None),
        ([HOST], [{"path_prefix": "/private/"}], "https://site.test/public/a", None),
        ([HOST], [{"host": "docs.site.test"}], "https://site.test/x", None),
        (
            [{"host": "site.test", "subdomains": True}],
            [{"host": "docs.site.test"}],
            "https://docs.site.test/x",
            "excluded",
        ),
        (
            [{"host": "site.test", "subdomains": True}],
            [{"host": "docs.site.test", "subdomains": True}],
            "https://a.docs.site.test/",
            "excluded",
        ),
        (
            [{"host": "site.test", "scheme": "https"}],
            [{"scheme": "http", "host": "site.test"}],
            "http://site.test/x",
            "out_of_scope",
        ),
        ([HOST], [{"scheme": "http", "host": "site.test"}], "http://site.test/x", "excluded"),
        ([HOST], [{"scheme": "http", "host": "site.test"}], "https://site.test/x", None),
        ([HOST], [{"host": "site.test", "port": 8080}], "http://site.test:8080/x", "out_of_scope"),
        (
            [{"host": "site.test", "port": 8080}],
            [{"host": "site.test", "port": 8080}],
            "http://site.test:8080/x",
            "excluded",
        ),
        ([{"host": "192.0.2.10"}], None, "http://192.0.2.10/", None),
        ([{"host": "192.0.2.10"}], None, "http://192.0.2.11/", "out_of_scope"),
        ([{"host": "[2001:db8::1]"}], None, "http://[2001:DB8:0::1]/", None),
        (
            [{"host": "site.test", "path_prefix": "/a/../guide/"}],
            None,
            "https://site.test/guide/x",
            None,
        ),
        (
            [{"host": "site.test", "path_prefix": "/g%75ide/"}],
            None,
            "https://site.test/guide/x",
            None,
        ),
        (
            [{"host": "site.test", "path_prefix": "/guide"}],
            None,
            "https://site.test/guidelines",
            None,
        ),
        (
            [{"host": "site.test", "path_prefix": "/guide/"}, {"host": "other.test"}],
            None,
            "https://other.test/z",
            None,
        ),
    ],
)
def test_table_c(
    include: list[dict[str, object]],
    exclude: list[dict[str, object]] | None,
    raw: str,
    expected: str | None,
) -> None:
    assert scope_of(include, exclude).check(url(raw)) == expected


def test_exclude_wins_over_include_but_no_include_is_out_of_scope() -> None:
    scope = scope_of([HOST], [HOST])
    assert scope.check(url("https://site.test/x")) == "excluded"
    assert scope.check(url("https://other.test/x")) == "out_of_scope"


def test_ip_literal_is_in_scope_only_when_named_exactly() -> None:
    scope = scope_of([HOST])
    for literal in ("http://192.0.2.10/", "http://[2001:db8::1]/", "http://127.0.0.1/"):
        assert scope.check(url(literal)) == "out_of_scope"


def test_default_port_follows_the_urls_scheme() -> None:
    scope = scope_of([HOST])
    assert scope.check(url("http://site.test:80/")) is None
    assert scope.check(url("https://site.test:443/")) is None
    assert scope.check(url("http://site.test:8080/")) == "out_of_scope"


def test_scope_values_are_checked() -> None:
    with pytest.raises(connector_api.InvalidValue):
        ScopeRule(host="Site.test")
    with pytest.raises(connector_api.InvalidValue):
        ScopeRule(host="192.0.2.1", subdomains=True)
    with pytest.raises(connector_api.InvalidValue):
        ScopeRule(host="single", subdomains=True)
    with pytest.raises(connector_api.InvalidValue):
        ScopeRule(path_prefix="x")
    with pytest.raises(connector_api.InvalidValue):
        ScopeRule(scheme="ftp")
    with pytest.raises(connector_api.InvalidValue):
        Scope([ScopeRule(host="site.test")])  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        Scope((ScopeRule(host="site.test"),)).check("https://site.test/")  # type: ignore[arg-type]
