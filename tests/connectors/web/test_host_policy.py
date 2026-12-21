"""Criterion 3: scheme, host and port rules."""

import pytest

from brain.connectors.web import host_policy
from brain.connectors.web.url_policy import Refused, WebUrl, normalise


def host_of(host: str) -> str | None:
    return host_policy.normal_host(host)


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("https://Site.TEST/", "https://site.test/"),
        ("https://site.test./x", "https://site.test/x"),
        ("https://site\u3002test\u3002/", "https://site.test/"),
        ("https://site\uff0etest/", "https://site.test/"),
        ("https://site\uff61test/", "https://site.test/"),
        ("https://bücher.test/", "https://xn--bcher-kva.test/"),
        ("https://BÜCHER.TEST/", "https://xn--bcher-kva.test/"),
        ("https://XN--BCHER-KVA.test/", "https://xn--bcher-kva.test/"),
        ("https://\uff53\uff49\uff54\uff45.test/", "https://site.test/"),
        ("https://faß.test/", "https://fass.test/"),
        ("https://[2001:DB8::0001]/", "https://[2001:db8::1]/"),
        ("https://[2001:db8:0:0:0:0:0:1]:8443/", "https://[2001:db8::1]:8443/"),
        ("https://192.0.2.10/x", "https://192.0.2.10/x"),
        ("https://single/x", "https://single/x"),
        ("https://a-b.test/", "https://a-b.test/"),
        ("https://1a.test/", "https://1a.test/"),
    ],
)
def test_hosts_in_normal_form(raw: str, text: str) -> None:
    url = normalise(raw)
    assert isinstance(url, WebUrl)
    assert url.text == text


@pytest.mark.parametrize(
    "host",
    [
        "127.1",
        "0x7f.0.0.1",
        "017700000001",
        "2130706433",
        "1.2.3",
        "site.123",
        "192.0.2.010",
        "192.0.2.256",
        "1.2.3.4.5",
        "a..test",
        "site.test..",
        ".test",
        "-a.test",
        "a-.test",
        "a_b.test",
        "a b.test",
        "site%2etest",
        "xn--zz.test",
        "xn--.test",
        "xn--bcher-kvb.test",
        "xn--abc-.test",
        "[fe80::1%25eth0]",
        "[fe80::1%eth0]",
        "[v1.x]",
        "[::1",
        "[]",
        "[1:2]",
        "[::g]",
        "[2001:db8::1]x",
        "",
        "ü" * 64 + ".test",
        "a" * 64 + ".test",
        ".".join(["a" * 63] * 4 + ["b"]),
        "$.test",
        "a:b:c.test",
    ],
)
def test_hosts_refused(host: str) -> None:
    assert host_of(host) is None
    assert normalise(f"https://{host}/") == Refused("host")


def test_label_and_name_length_bounds() -> None:
    assert host_of("a" * 63 + ".test") == "a" * 63 + ".test"
    assert host_of("a" * 64 + ".test") is None
    name = ".".join(["a" * 61] * 4 + ["b"])  # 4 * 62 + 1 = 249 characters
    assert host_of(name) == name
    just_fits = ".".join(["a" * 63, "a" * 63, "a" * 63, "a" * 61])  # 63*3 + 61 + 3 = 253
    assert len(just_fits) == 253
    assert host_of(just_fits) == just_fits
    assert host_of(just_fits + "a") is None  # 254 characters
    assert host_of("a" * 63 + "." + just_fits[64:] + "x") is None


def test_host_label_of_fullwidth_letters_maps_to_ascii() -> None:
    assert host_of("\uff32\uff25\uff21\uff2c.test") == "real.test"


def test_ip_literal_helpers() -> None:
    assert host_policy.is_ip_literal("[::1]")
    assert host_policy.is_ip_literal("192.0.2.1")
    assert not host_policy.is_ip_literal("site.test")
    assert not host_policy.is_ip_literal("1a.test")


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("https://site.test:443/x", "https://site.test/x"),
        ("http://site.test:80/x", "http://site.test/x"),
        ("https://site.test:80/x", "https://site.test:80/x"),
        ("http://site.test:443/x", "http://site.test:443/x"),
        ("http://site.test:8080/x", "http://site.test:8080/x"),
        ("https://site.test:1/", "https://site.test:1/"),
        ("https://site.test:65535/", "https://site.test:65535/"),
        ("https://site.test/", "https://site.test/"),
    ],
)
def test_ports(raw: str, text: str) -> None:
    url = normalise(raw)
    assert isinstance(url, WebUrl)
    assert url.text == text


@pytest.mark.parametrize(
    "port",
    [
        "",
        "0",
        "0443",
        "+80",
        "-1",
        "65536",
        "99999",
        "000080",
        "1" * 5000,
        "8o",
        "٣",
        " 80",
        "80 ",
        "1.5",
    ],
)
def test_ports_refused(port: str) -> None:
    assert normalise(f"https://site.test:{port}/") == Refused("port")


def test_host_is_checked_before_port() -> None:
    assert normalise("https://a..test:0/") == Refused("host")


def test_split_authority() -> None:
    assert host_policy.split_authority("site.test") == ("site.test", None)
    assert host_policy.split_authority("site.test:80") == ("site.test", "80")
    assert host_policy.split_authority("[::1]:80") == ("[::1]", "80")
    assert host_policy.split_authority("[::1]") == ("[::1]", None)
    assert host_policy.split_authority("[::1") is None
    assert host_policy.split_authority("[::1]80") is None
    assert host_policy.split_authority("a:b:c") == ("a:b", "c")
