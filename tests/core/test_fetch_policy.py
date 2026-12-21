"""URL, host, port and scheme rules and the normal form (M04-1 criterion 3; pure)."""

from __future__ import annotations

import random

import pytest

from brain.core import connector_fields, text_policy
from brain.core.connector_errors import FetchRefused
from brain.core.fetch_policy import (
    Url,
    parse_origin,
    parse_url,
    redirect_target,
    resolve_reference,
)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (42, "url"),
        ("", "url"),
        ("https://site.test/a b", "url"),
        ("https://site.test/a\tb", "url"),
        ("https://site.test/a\r\nb", "url"),
        ("https://site.test/\x00", "url"),
        ("https://site.test/\u00e9", "url"),
        ("https://site.test/\ud800", "url"),
        ("https://site.test/" + "a" * 2048, "url"),
        ("https://site.test\\@other.test/", "url"),
        ("https://site.test/a\\b", "url"),
        ("https://user@site.test/", "url"),
        ("https://@site.test/", "url"),
        ("https://user:pw@site.test/", "url"),
        ("https://site%2etest/", "url"),
        ("https:///path", "url"),
        ("https://", "url"),
        ("site.test/path", "url"),
        ("//site.test/path", "url"),
        ("ftp://site.test/", "scheme"),
        ("file:///etc/passwd", "scheme"),
        ("javascript:alert(1)", "scheme"),
        ("gopher://site.test/", "scheme"),
        ("https://127.1/", "host"),
        ("https://2130706433/", "host"),
        ("https://0x7f.1/", "host"),
        ("https://0x7f000001/", "host"),
        ("https://017700000001/", "host"),
        ("https://0177.0.0.1/", "host"),
        ("https://127.000.0.1/", "host"),
        ("https://1.2.3/", "host"),
        ("https://site.123/", "host"),
        ("https://site.test./", "host"),
        ("https://-site.test/", "host"),
        ("https://site-.test/", "host"),
        ("https://si_te.test/", "host"),
        ("https://" + "a" * 64 + ".test/", "host"),
        ("https://" + ("a" * 60 + ".") * 5 + "test/", "host"),
        ("https://[fe80::1%25eth0]/", "url"),
        ("https://[::1/", "host"),
        ("https://[::g]/", "host"),
        ("https://[127.0.0.1]/", "host"),
        ("https://::1/", "host"),
        ("https://site.test:/", "port"),
        ("https://site.test:0/", "port"),
        ("https://site.test:65536/", "port"),
        ("https://site.test:0443/", "port"),
        ("https://site.test:+443/", "port"),
        ("https://site.test:-1/", "port"),
        ("https://site.test:44 3/", "url"),
        ("https://site.test:4a/", "port"),
        ("https://[::1]:/", "port"),
        ("https://[::1]x/", "url"),
    ],
)
def test_refused(url: object, reason: str) -> None:
    with pytest.raises(FetchRefused) as info:
        parse_url(url)
    assert info.value.reason == reason


@pytest.mark.parametrize(
    ("url", "normal"),
    [
        ("HTTPS://Site.TEST", "https://site.test/"),
        ("https://site.test:443/a?b=c#frag", "https://site.test/a?b=c"),
        ("http://site.test:80/", "http://site.test/"),
        ("http://site.test:443/", "http://site.test:443/"),
        ("https://site.test:8443/x", "https://site.test:8443/x"),
        ("https://[2001:DB8:0:0::1]:8080/", "https://[2001:db8::1]:8080/"),
        ("https://[::FFFF:127.0.0.1]/", "https://[::ffff:127.0.0.1]/"),
        ("https://192.0.2.1/", "https://192.0.2.1/"),
        ("https://site.test?q", "https://site.test/?q"),
        ("https://a-b.c1.test/%20x", "https://a-b.c1.test/%20x"),
    ],
)
def test_normal_form(url: str, normal: str) -> None:
    assert parse_url(url).text == normal


def test_parts_are_split_once() -> None:
    url = parse_url("https://Site.Test:8443/p/q?x=1#f")
    assert url == Url("https", "site.test", 8443, "/p/q?x=1")
    assert url.origin == ("https", "site.test", 8443)
    assert url.authority == "site.test:8443"
    assert parse_url("https://[::1]/").literal is not None
    assert parse_url("https://a.b2/").literal is None


def test_origins() -> None:
    assert parse_origin("https://API.site.test").origin_text == "https://api.site.test"
    assert parse_origin("http://site.test:8080").origin_text == "http://site.test:8080"
    for bad in ("https://site.test/", "https://site.test/x", "https://site.test?q", "ftp://x.test"):
        with pytest.raises(FetchRefused):
            parse_origin(bad)


# RFC 3986 section 5.4 (normal and abnormal examples, with the strict parser's answers).
BASE = "http://a.test/b/c/d;p?q"
RFC_EXAMPLES = {
    "g": "http://a.test/b/c/g",
    "./g": "http://a.test/b/c/g",
    "g/": "http://a.test/b/c/g/",
    "/g": "http://a.test/g",
    "//g.test": "http://g.test",
    "?y": "http://a.test/b/c/d;p?y",
    "g?y": "http://a.test/b/c/g?y",
    "#s": "http://a.test/b/c/d;p?q",
    "g#s": "http://a.test/b/c/g",
    "g?y#s": "http://a.test/b/c/g?y",
    ";x": "http://a.test/b/c/;x",
    "g;x": "http://a.test/b/c/g;x",
    "": "http://a.test/b/c/d;p?q",
    ".": "http://a.test/b/c/",
    "./": "http://a.test/b/c/",
    "..": "http://a.test/b/",
    "../": "http://a.test/b/",
    "../g": "http://a.test/b/g",
    "../..": "http://a.test/",
    "../../g": "http://a.test/g",
    "../../../g": "http://a.test/g",
    "../../../../g": "http://a.test/g",
    "/./g": "http://a.test/g",
    "/../g": "http://a.test/g",
    "g.": "http://a.test/b/c/g.",
    ".g": "http://a.test/b/c/.g",
    "g..": "http://a.test/b/c/g..",
    "..g": "http://a.test/b/c/..g",
    "./../g": "http://a.test/b/g",
    "./g/.": "http://a.test/b/c/g/",
    "g/./h": "http://a.test/b/c/g/h",
    "g/../h": "http://a.test/b/c/h",
    "g;x=1/./y": "http://a.test/b/c/g;x=1/y",
    "g;x=1/../y": "http://a.test/b/c/y",
    "g?y/./x": "http://a.test/b/c/g?y/./x",
    "https://other.test/x/../y": "https://other.test/y",
}


@pytest.mark.parametrize(("reference", "target"), RFC_EXAMPLES.items())
def test_relative_references_resolve_per_rfc_3986(reference: str, target: str) -> None:
    base = parse_url(BASE)
    resolved = resolve_reference(base, reference)
    assert parse_url(resolved).text == parse_url(target).text


@pytest.mark.parametrize(
    "location",
    [
        "http:g",  # strict: an absolute reference without authority
        "/a b",
        "/a\\b",
        "\\\\evil.test/",
        "//user@evil.test/",
        "https://evil.test/\u00e9",
        "https://[fe80::1%25eth0]/",
        "file:///etc/passwd",
        "//127.1/",
        "",
    ],
)
def test_bad_locations_are_redirect_url(location: str) -> None:
    base = parse_url("http://a.test/b")
    if location == "":
        assert redirect_target(base, location).text == "http://a.test/b"
        return
    with pytest.raises(FetchRefused) as info:
        redirect_target(base, location)
    assert info.value.reason == "redirect_url"
    assert info.value.__context__ is None


_LABEL_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789-"
_PATH_CHARS = "".join(chr(c) for c in range(0x21, 0x7F) if chr(c) not in "\\#?")


def _random_url(rng: random.Random) -> str:
    def label() -> str:
        size = rng.randint(1, 12)
        text = "".join(rng.choice(_LABEL_CHARS) for _ in range(size)).strip("-") or "a"
        return text.upper() if rng.random() < 0.1 else text

    pick = rng.random()
    if pick < 0.6:
        host = (
            ".".join(label() for _ in range(rng.randint(0, 3)))
            + "."
            + rng.choice(("test", "example", "a1", "x-y"))
        )
        host = host.lstrip(".")
    elif pick < 0.8:
        host = ".".join(str(rng.randint(0, 255)) for _ in range(4))
    else:
        host = f"[{':'.join(format(rng.getrandbits(16), 'x') for _ in range(8))}]"
    scheme = rng.choice(("http", "https", "HTTP", "Https"))
    port = rng.choice(("", ":80", ":443", f":{rng.randint(1, 65535)}"))
    path = "/" + "".join(rng.choice(_PATH_CHARS) for _ in range(rng.randint(0, 40)))
    query = "?" + "".join(rng.choice(_PATH_CHARS + "?") for _ in range(rng.randint(0, 20)))
    fragment = "#" + "".join(rng.choice(_PATH_CHARS) for _ in range(rng.randint(0, 5)))
    return (
        f"{scheme}://{host}{port}"
        + (path if rng.random() < 0.8 else "")
        + (query if rng.random() < 0.3 else "")
        + (fragment if rng.random() < 0.2 else "")
    )


@pytest.mark.parametrize("seed", range(10))
def test_returned_urls_are_canonical(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(500):
        raw = _random_url(rng)
        url = parse_url(raw)
        text = url.text
        assert text_policy.text_ok(text, text_policy.MAX_URL_BYTES), raw
        assert connector_fields.canonical_url(text) == text, raw
        assert parse_url(text) == url, raw  # the normal form is a fixed point
        assert url.origin_text == text[: len(url.origin_text)]
        assert ":80/" not in text or url.scheme != "http"
        assert ":443/" not in text or url.scheme != "https"
