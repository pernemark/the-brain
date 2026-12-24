"""Criterion 9 of M04-2: the scope decision (table C). Criteria 2 and 3 of M12-47: an exclude rule
without a port covers every port."""

import dataclasses
import random

import pytest

from brain.connectors.web.config_policy import parse_config, parse_rules
from brain.connectors.web.host_policy import DEFAULT_PORTS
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


OTHER_PORT = 8088
# name: (the exclude rule, host and path it covers, host and path it does not cover)
EXCLUDES: dict[str, tuple[dict[str, object], tuple[str, str], tuple[str, str]]] = {
    "prefix": (
        {"path_prefix": "/private/"},
        ("site.test", "/private/a"),
        ("site.test", "/private"),
    ),
    "host": ({"host": "site.test"}, ("site.test", "/x"), ("docs.site.test", "/x")),
    "host and prefix": (
        {"host": "site.test", "path_prefix": "/private/"},
        ("site.test", "/private/a"),
        ("docs.site.test", "/private/a"),
    ),
    "subdomains": (
        {"host": "site.test", "subdomains": True},
        ("docs.site.test", "/x"),
        ("evilsite.test", "/x"),
    ),
    "an IPv4 literal": ({"host": "192.0.2.10"}, ("192.0.2.10", "/x"), ("192.0.2.11", "/x")),
    "an IPv6 literal": (
        {"host": "[2001:DB8:0::1]"},
        ("[2001:db8::1]", "/x"),
        ("[2001:db8::2]", "/x"),
    ),
    "a rule host with a trailing dot": (
        {"host": "Site.test."},
        ("site.test", "/x"),
        ("docs.site.test", "/x"),
    ),
    "an address with a trailing dot": (
        {"host": "site.test"},
        ("SITE.test.", "/x"),
        ("docs.site.test.", "/x"),
    ),
    "a percent-encoded prefix": (
        {"path_prefix": "/priv%61te/%c3%a4/"},
        ("site.test", "/pr%69vate/\u00e4/a"),
        ("site.test", "/private/a"),
    ),
    "an encoded slash": (
        {"path_prefix": "/a%2fb/"},
        ("site.test", "/a%2Fb/x"),
        ("site.test", "/a/c/x"),
    ),
}


def every_address() -> Scope:
    """Includes every host of ``EXCLUDES`` on the default ports and on ``OTHER_PORT``."""
    hosts = {address[0] for _, *pair in EXCLUDES.values() for address in pair}
    return parse_rules(
        [{"host": host} | port for host in hosts for port in ({}, {"port": OTHER_PORT})]
    )


@pytest.mark.parametrize("name", EXCLUDES)
@pytest.mark.parametrize("with_scheme", [False, True])
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_an_exclude_rule_covers_every_port_it_does_not_name(
    scheme: str, with_scheme: bool, name: str
) -> None:
    rule, (host, path), (far_host, far_path) = EXCLUDES[name]
    if with_scheme:
        rule = rule | {"scheme": scheme}
    include = every_address().include
    default = DEFAULT_PORTS[scheme]
    ports = {"": default, f":{default}": default, f":{OTHER_PORT}": OTHER_PORT}
    for written, port in ports.items():
        covered = url(f"{scheme}://{host}{written}{path}")
        assert Scope(include).check(covered) is None
        for rule_port, expected in (
            (None, "excluded"),
            (default, "excluded" if port == default else None),
            (OTHER_PORT, "excluded" if port == OTHER_PORT else None),
            (9099, None),
        ):
            named = rule if rule_port is None else rule | {"port": rule_port}
            scope = Scope(include, scope_of([HOST], [named]).exclude)
            assert scope.check(covered) == expected, (written, rule_port)
            assert scope.check(url(f"{scheme}://{far_host}{written}{far_path}")) is None


@pytest.mark.parametrize(("scheme", "other"), [("http", "https"), ("https", "http")])
def test_an_exclude_rule_with_a_scheme_covers_every_port_of_that_scheme(
    scheme: str, other: str
) -> None:
    scope = Scope(
        every_address().include, scope_of([HOST], [{"host": "site.test", "scheme": scheme}]).exclude
    )
    for port in ("", f":{OTHER_PORT}"):
        assert scope.check(url(f"{scheme}://site.test{port}/x")) == "excluded"
        assert scope.check(url(f"{other}://site.test{port}/x")) is None


def test_generated_exclude_rules() -> None:
    """Criterion 3. ``before`` is the meaning up to M12-47: the default port of the URL's scheme."""
    rng = random.Random(20261224)
    hosts = ["site.test", "docs.site.test", "a.docs.site.test", "other.test", "[2001:db8::1]"]
    ports = [80, 443, 8088, 8443]
    prefixes = ["/", "/a", "/a/", "/a/b/", "/%C3%A4/"]
    urls = [
        url(f"{scheme}://{host}:{port}{prefix}x")
        for scheme in DEFAULT_PORTS
        for host in hosts
        for port in ports
        for prefix in prefixes
    ]

    def rule() -> ScopeRule:
        host = rng.choice([None, *hosts])
        subdomains = host is not None and not host.startswith("[") and rng.random() < 0.5
        port = rng.choice([None, None, *ports])
        return ScopeRule(
            rng.choice([None, "http", "https"]), host, subdomains, port, rng.choice(prefixes)
        )

    def ported(of: ScopeRule, port: int) -> ScopeRule:
        return dataclasses.replace(of, port=port)

    everything = tuple(ScopeRule(port=port) for port in ports)
    more = 0
    for _ in range(300):
        exclude = rule()
        some = tuple(rule() for _ in range(3))
        each = Scope(everything, tuple(ported(exclude, port) for port in ports))
        for address in urls:
            covered = Scope(everything, (exclude,)).check(address) == "excluded"
            if exclude.port is not None:
                assert not covered or address.effective_port == exclude.port
                continue
            before = ported(exclude, DEFAULT_PORTS[address.scheme])
            covered_before = Scope(everything, (before,)).check(address) == "excluded"
            assert covered or not covered_before
            assert covered == (each.check(address) == "excluded")
            more += covered and not covered_before
            # An exclude rule only takes away: what is in scope now was in scope before.
            if Scope(some, (exclude,)).check(address) is None:
                assert Scope(some, (before,)).check(address) is None
                assert Scope(some).check(address) is None
    assert more > 1000  # not vacuous: addresses only the new meaning covers
