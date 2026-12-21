"""Criterion 7: what a ``WebUrl`` is, over a seeded generator of at least 5000 URLs."""

import ipaddress

import pytest

from brain.connectors.web import host_policy, url_policy
from brain.connectors.web.url_policy import (
    MAX_URL_LENGTH,
    URL_REASONS,
    QueryRule,
    QueryRules,
    Refused,
    WebUrl,
    normalise,
)
from brain.core import connector_api, connector_fields

RULESETS = [
    QueryRules(),
    QueryRules(sort=True),
    QueryRules((QueryRule("prefix", "utm_"), QueryRule("name", "sessionid")), sort=True),
    QueryRules((QueryRule("name", "a"), QueryRule("prefix", "p"))),
]
LETTERS = set("abcdefghijklmnopqrstuvwxyz")


def fetch_layer_host_ok(host: str) -> bool:
    """M04-1 criterion 3 as quoted in docs/work/M04-2.md: lower-case LDH name whose last label
    starts with a letter, a canonical dotted-decimal IPv4 literal, or a bracketed IPv6 literal
    without a zone."""
    if host.startswith("["):
        inner = host[1:-1]
        return (
            host.endswith("]") and "%" not in inner and str(ipaddress.IPv6Address(inner)) == inner
        )
    if host[-1:] == ".":
        return False
    labels = host.split(".")
    if all(label.isdigit() for label in labels):
        return str(ipaddress.IPv4Address(host)) == host
    last_ok = labels[-1][0] in LETTERS
    ldh = all(
        1 <= len(label) <= 63
        and set(label) <= LETTERS | set("0123456789-")
        and not label.startswith("-")
        and not label.endswith("-")
        for label in labels
    )
    return last_ok and ldh and len(host) <= 253


def check(url: WebUrl, rules: QueryRules) -> None:
    text = url.text
    assert text.isascii()
    assert all("!" <= c <= "~" for c in text)
    assert len(text) <= MAX_URL_LENGTH
    assert connector_api.text_ok(text, connector_api.MAX_URL_BYTES)
    assert connector_fields.canonical_url(text) == text
    # "Connector items" rule 12.
    assert url.scheme == url.scheme.lower() in ("http", "https")
    assert url.host == url.host.lower()
    assert url.port != {"http": 80, "https": 443}[url.scheme]
    assert url.port is None or 1 <= url.port <= 65535
    assert " " not in text
    assert fetch_layer_host_ok(url.host), url.host
    assert type(url.path) is str
    assert url.path.startswith("/")
    assert url.query != ""
    assert "#" not in text
    again = normalise(text, query=rules)
    assert again == url
    assert isinstance(again, WebUrl)
    assert again.text == text


def test_generator_size_and_variety(generated_urls: list[str]) -> None:
    assert len(generated_urls) >= 5000
    results = [normalise(raw) for raw in generated_urls]
    urls = [r for r in results if isinstance(r, WebUrl)]
    refused = {r.reason for r in results if isinstance(r, Refused)}
    assert len(urls) > 1000
    assert refused == set(URL_REASONS)


@pytest.mark.parametrize("rules", RULESETS, ids=range(len(RULESETS)))
def test_every_result_is_refused_or_a_web_url_with_every_property(
    generated_urls: list[str], rules: QueryRules
) -> None:
    kept = 0
    for raw in generated_urls:
        result = normalise(raw, query=rules)
        if isinstance(result, Refused):
            assert result.reason in URL_REASONS
        else:
            assert isinstance(result, WebUrl)
            check(result, rules)
            kept += 1
    assert kept > 1000


def test_relative_results_have_every_property_too(generated_urls: list[str]) -> None:
    base = normalise("https://site.test/a/b/c.html?x=1")
    assert isinstance(base, WebUrl)
    for raw in generated_urls[::7]:
        for tail in (raw, "/".join(raw.split("/")[3:]), "../" + raw.rpartition("/")[2]):
            result = normalise(tail, base=base)
            if isinstance(result, WebUrl):
                check(result, QueryRules())


def test_max_url_length_equals_the_cores() -> None:
    assert url_policy.MAX_URL_LENGTH == connector_fields.MAX_URL_LENGTH == 2048


def test_constructor_refuses_what_normalise_would_not_produce() -> None:
    good = normalise("https://site.test:8080/a%2Fb?x=1")
    assert isinstance(good, WebUrl)
    assert WebUrl("https", "site.test", 8080, "/a%2Fb", "x=1") == good
    bad = [
        ("ftp", "site.test", None, "/", None),
        ("HTTPS", "site.test", None, "/", None),
        ("https", "Site.test", None, "/", None),
        ("https", "site.test.", None, "/", None),
        ("https", "127.1", None, "/", None),
        ("https", "site.test", 443, "/", None),
        ("http", "site.test", 80, "/", None),
        ("https", "site.test", 0, "/", None),
        ("https", "site.test", 65536, "/", None),
        ("https", "site.test", True, "/", None),
        ("https", "site.test", None, "", None),
        ("https", "site.test", None, "a", None),
        ("https", "site.test", None, "/a/../b", None),
        ("https", "site.test", None, "/a b", None),
        ("https", "site.test", None, "/%7e", None),
        ("https", "site.test", None, "/%2f", None),
        ("https", "site.test", None, "/", ""),
        ("https", "site.test", None, "/", "a=1&&b"),
        ("https", "site.test", None, "/", "a b"),
        ("https", "site.test", None, "/" + "a" * 2100, None),
        (b"https", "site.test", None, "/", None),
    ]
    for fields in bad:
        with pytest.raises(connector_api.InvalidValue):
            WebUrl(*fields)  # type: ignore[arg-type]
    with pytest.raises(AttributeError):
        good.path = "/x"  # type: ignore[misc]


def test_effective_port() -> None:
    url = normalise("http://site.test/")
    other = normalise("http://site.test:8080/")
    assert isinstance(url, WebUrl)
    assert isinstance(other, WebUrl)
    assert (url.effective_port, other.effective_port) == (80, 8080)
    assert host_policy.DEFAULT_PORTS == {"http": 80, "https": 443}
