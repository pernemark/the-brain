"""Absolute URLs (M09-3 criterion 3). Hosts are reserved example hosts and documentation IPs."""

from __future__ import annotations

import pytest

from tests.references.support import parse_text, targets

TAKEN = [
    ("HTTPS://Example.ORG:443/a?b=1#c", "url:https://example.org/a?b=1"),
    ("http://example.org:80/", "url:http://example.org/"),
    ("http://example.org:8080", "url:http://example.org:8080"),
    ("https://example.org", "url:https://example.org"),
    ("https://example.org/", "url:https://example.org/"),
    ("https://example.org:65535/", "url:https://example.org:65535/"),
    ("https://example.org:1/", "url:https://example.org:1/"),
    ("http://example.org:443/", "url:http://example.org:443/"),
    ("https://[2001:DB8::1]/x", "url:https://[2001:db8::1]/x"),
    ("https://[2001:db8::1]:8443/x", "url:https://[2001:db8::1]:8443/x"),
    ("https://192.0.2.1/x", "url:https://192.0.2.1/x"),
    ("https://198.51.100.7:81/", "url:https://198.51.100.7:81/"),
    ("https://a-b.example.com/x", "url:https://a-b.example.com/x"),
    ("https://example.org/a%2Fb?q=%20", "url:https://example.org/a%2Fb?q=%20"),
    ("https://example.org/ü?x=é", "url:https://example.org/ü?x=é"),
    ("https://example.org?a=1", "url:https://example.org?a=1"),
    ("https://example.org#frag", "url:https://example.org"),
    ("see https://example.org/a.", "url:https://example.org/a"),
    ("see https://example.org/a, and", "url:https://example.org/a"),
    ("https://example.org/a;", "url:https://example.org/a"),
    ("https://example.org/a:", "url:https://example.org/a"),
    ("https://example.org/a!?", "url:https://example.org/a"),
    ("'https://example.org/a'", "url:https://example.org/a"),
    ("*https://example.org/a*", "url:https://example.org/a"),
    ("(see https://example.org/a_(b))", "url:https://example.org/a_(b)"),
    ("https://example.org/a).", "url:https://example.org/a"),
    ("[https://example.org/a]", "url:https://example.org/a"),
    ("https://example.org/a[1]", "url:https://example.org/a[1]"),
    ("<https://example.org/x>", "url:https://example.org/x"),
    ('"https://example.org/x"', "url:https://example.org/x"),
    ("`https://example.org/x`", "url:https://example.org/x"),
    ('[t](https://example.org/y "title")', "url:https://example.org/y"),
    ("[t](<https://example.org/y>)", "url:https://example.org/y"),
    ("[t](  https://example.org/y)", "url:https://example.org/y"),
    ("[t](https://example.org/a_(b))", "url:https://example.org/a_(b)"),
    ("[id]: https://example.net/ref", "url:https://example.net/ref"),
    ("  [id]: <https://example.net/ref>", "url:https://example.net/ref"),
    ('<a href="https://example.org/z">x</a>', "url:https://example.org/z"),
    ("<a href='https://example.org/z'>x</a>", "url:https://example.org/z"),
    ("<a HREF = 'https://example.org/z'>", "url:https://example.org/z"),
    ("https://exa mple.org", "url:https://exa"),
    ("https://EXAMPLE.com/CaSe", "url:https://example.com/CaSe"),
]

DROPPED = [
    ("https://user:pw@example.org/", "credentials"),
    ("https://user@example.org/", "credentials"),
    ("[t](https://user:pw@example.org/x)", "credentials"),
    ("https://example.org:0443/", "host"),
    ("https://example.org:99999/", "host"),
    ("https://example.org:0/", "host"),
    ("https://example.org:65536/", "host"),
    ("https://example.org:/", "host"),
    ("https://example.org:ab/", "host"),
    ("https://bücher.example/", "host"),
    ("https://exa_mple.org/", "host"),
    ("https://example..org/", "host"),
    ("https://example.org./", "host"),
    ("https:///x", "host"),
    ("https://[::1/x", "host"),
    ("https://[xyz]/x", "host"),
    ("https://" + "a" * 254 + ".org/", "host"),
    ("https://example.org/" + "a" * 2100, "too_long"),
    ("https://example.org/a\x01b", "invalid"),
    ("[t](mailto:someone@example.org)", "scheme"),
    ("[t](file:///tmp/x)", "scheme"),
    ("[t](javascript:alert(1))", "scheme"),
    ("[t](data:text/plain;base64,AAAA)", "scheme"),
    ("<mailto:someone@example.org>", "scheme"),
    ('<a href="ftp://example.org/x">', "scheme"),
    ("[t](http:example.org)", "scheme"),
]


@pytest.mark.parametrize(("text", "expected"), TAKEN)
def test_url_is_taken_in_normal_form(text: str, expected: str) -> None:
    parsed = parse_text(text)
    assert [ref.target for ref in parsed.references] == [expected]
    assert [ref.kind for ref in parsed.references] == ["url"]
    assert parsed.dropped == ()


@pytest.mark.parametrize(("text", "reason"), DROPPED)
def test_url_is_dropped_with_a_reason(text: str, reason: str) -> None:
    parsed = parse_text(text)
    assert parsed.references == ()
    assert parsed.dropped == ((reason, 1),)


def test_at_least_forty_cases() -> None:
    assert len(TAKEN) + len(DROPPED) >= 40


def test_credentials_are_kept_nowhere() -> None:
    parsed = parse_text("go to https://user:pw@example.org/secret-path now")
    assert "pw" not in repr(parsed)
    assert "secret-path" not in repr(parsed)
    assert parsed.dropped == (("credentials", 1),)


def test_a_dropped_candidate_is_counted_once_in_a_link() -> None:
    assert parse_text("<https://u:p@example.org/> [a](https://u:p@example.org/)").dropped == (
        ("credentials", 2),
    )


def test_two_urls_in_one_text() -> None:
    assert targets("https://example.org/a and https://example.com/b") == [
        "url:https://example.org/a",
        "url:https://example.com/b",
    ]
