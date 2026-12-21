"""Criterion 2: input, order of checks and refusals (table B)."""

import time

import pytest

from brain.connectors.web import url_policy
from brain.connectors.web.url_policy import URL_REASONS, Refused, WebUrl, normalise
from brain.core import connector_api


def web_url(raw: str) -> WebUrl:
    result = normalise(raw)
    assert isinstance(result, WebUrl)
    return result


BASE = web_url("https://site.test/a/b/c.html")

TABLE_B = [
    ("javascript:alert(1)", "scheme"),
    ("mailto:a@site.test", "scheme"),
    ("data:text/html,x", "scheme"),
    ("file:///etc/passwd", "scheme"),
    ("ftp://site.test/", "scheme"),
    ("FTP://site.test/", "scheme"),
    ("tel:+10005550100", "scheme"),
    ("1a:b", "scheme"),
    (":x", "scheme"),
    ("https://user:pw@site.test/", "credentials"),
    ("https://@site.test/", "credentials"),
    ("https://user@site.test:99999/", "credentials"),
    ("https://site.test/a\\b", "backslash"),
    ("https:\\\\site.test\\", "backslash"),
    ("https://site.test/a\tb", "control"),
    ("https://site.test/a\nb", "control"),
    ("https://site.test/a\rb", "control"),
    ("https://site.test/\x7f", "control"),
    ("https://site.test/\x85", "control"),
    ("https://site.test/\x9f", "control"),
    ("https://site.test/\x0b", "control"),
    ("https://site.test/\x00", "text"),
    ("https://site.test/\ud800", "text"),
    ("https://site.test/" + "a" * 8176, "text"),
    ("", "empty"),
    ("   ", "empty"),
    ("\t\n\x0c\r ", "empty"),
    ("/x", "relative"),
    ("x", "relative"),
    ("//site.test/x", "relative"),
    ("?q=1", "relative"),
    ("#f", "relative"),
    ("https://127.1/", "host"),
    ("https://0x7f.0.0.1/", "host"),
    ("https://017700000001/", "host"),
    ("https://2130706433/", "host"),
    ("https://1.2.3/", "host"),
    ("https://site.123/", "host"),
    ("https://a..test/", "host"),
    ("https://-a.test/", "host"),
    ("https://a_b.test/", "host"),
    ("https://site%2etest/", "host"),
    ("https://xn--zz.test/", "host"),
    ("https://[fe80::1%25eth0]/", "host"),
    ("https://[v1.x]/", "host"),
    ("https:///x", "host"),
    ("https:", "host"),
    ("https:x", "host"),
    ("https://site.test:/", "port"),
    ("https://site.test:0/", "port"),
    ("https://site.test:0443/", "port"),
    ("https://site.test:+80/", "port"),
    ("https://site.test:65536/", "port"),
]


@pytest.mark.parametrize(("raw", "reason"), TABLE_B, ids=[repr(row[0])[:50] for row in TABLE_B])
def test_table_b(raw: str, reason: str) -> None:
    assert normalise(raw) == Refused(reason)


def test_reasons_are_exactly_the_documented_tuple() -> None:
    assert URL_REASONS == (
        "text",
        "empty",
        "control",
        "backslash",
        "relative",
        "scheme",
        "credentials",
        "host",
        "port",
        "too_long",
    )
    assert {reason for _, reason in TABLE_B} | {"too_long"} == set(URL_REASONS)


def test_http_x_with_a_base_is_refused_host() -> None:
    assert normalise("http:x", base=BASE) == Refused("host")


def test_only_the_five_ascii_blanks_are_trimmed() -> None:
    assert normalise(" \t\n\x0c\rhttps://site.test/a \t\n\x0c\r") == normalise(
        "https://site.test/a"
    )
    for blank in ("\u00a0", "\u2003", "\u3000", "\ufeff"):
        assert normalise(blank + "https://site.test/a") == Refused("scheme"), repr(blank)
        trailing = normalise("https://site.test/a" + blank)
        assert isinstance(trailing, WebUrl), repr(blank)
        assert trailing.path != "/a", repr(blank)  # kept inside the path, as an escape


def test_empty_is_a_reference_only_with_a_base() -> None:
    assert normalise("", base=BASE) == BASE
    assert normalise("", base=None) == Refused("empty")


def test_order_of_checks() -> None:
    # text before everything, then trim and empty, control before backslash, then scheme.
    assert normalise("ftp://x\x00\t\\") == Refused("text")
    assert normalise("ftp://x\t\\") == Refused("control")
    assert normalise("ftp://x\\") == Refused("backslash")
    assert normalise("ftp://u@x:0/") == Refused("scheme")
    assert normalise("https://u@x_y:0/") == Refused("credentials")
    assert normalise("https://x_y:0/") == Refused("host")
    assert normalise("https://site.test:0/" + "a" * 3000) == Refused("port")


def test_length_bounds_of_the_normal_form() -> None:
    prefix = "https://site.test/"
    ok = normalise(prefix + "a" * (url_policy.MAX_URL_LENGTH - len(prefix)))
    assert isinstance(ok, WebUrl)
    assert len(ok.text) == url_policy.MAX_URL_LENGTH
    over = normalise(prefix + "a" * (url_policy.MAX_URL_LENGTH - len(prefix) + 1))
    assert over == Refused("too_long")
    # Normalisation can lengthen (a space becomes %20) or shorten (an escape of a letter).
    assert normalise(prefix + " a" * 600) == Refused("too_long")
    short = normalise(prefix + "%61" * 700)
    assert isinstance(short, WebUrl)
    assert short.text == prefix + "a" * 700


def test_exactly_8192_bytes_passes_the_text_step_then_is_too_long() -> None:
    prefix = "https://site.test/"
    char = "\U0001f600"  # 4 bytes in UTF-8
    raw = prefix + char * ((connector_api.MAX_URL_BYTES - len(prefix)) // 4) + "ab"
    assert len(raw.encode("utf-8")) == connector_api.MAX_URL_BYTES == 8192
    assert normalise(raw) == Refused("too_long")
    assert normalise(raw + "a") == Refused("text")


def test_default_query_is_the_empty_rule_set() -> None:
    assert normalise("https://site.test/?a=1") == normalise(
        "https://site.test/?a=1", query=url_policy.QueryRules()
    )


@pytest.mark.parametrize("bad", [None, b"https://site.test/", 5, ["https://site.test/"]])
def test_non_str_raw_is_a_programming_error(bad: object) -> None:
    with pytest.raises(connector_api.InvalidValue):
        normalise(bad)  # type: ignore[arg-type]


def test_str_subclass_raw_is_a_programming_error() -> None:
    class Text(str):
        pass

    with pytest.raises(connector_api.InvalidValue):
        normalise(Text("https://site.test/"))


@pytest.mark.parametrize("bad", ["https://site.test/", 5, object()])
def test_wrong_base_type_is_a_programming_error(bad: object) -> None:
    with pytest.raises(connector_api.InvalidValue):
        normalise("x", base=bad)  # type: ignore[arg-type]


def test_wrong_query_type_is_a_programming_error() -> None:
    with pytest.raises(connector_api.InvalidValue):
        normalise("https://site.test/", query=None)  # type: ignore[arg-type]


def test_refused_is_an_exact_frozen_value() -> None:
    assert Refused("host") == Refused("host")
    with pytest.raises(AttributeError):
        Refused("host").reason = "port"  # type: ignore[misc]
    for bad in ("other", "", 3):
        with pytest.raises(connector_api.InvalidValue):
            Refused(bad)  # type: ignore[arg-type]


def test_parser_is_linear_on_hostile_input() -> None:
    patterns = [
        "https://site.test/" + "/." * 2000,
        "https://site.test/" + "a/../" * 1500,
        "https://site.test/" + "%" * 2000,
        "https://site.test/?" + "&" * 4000,
        "https://site.test/?" + "a=1&" * 1500,
        "https://" + "a." * 100 + "test/",
        "https://site.test/" + "%2e%2e/" * 1000,
    ]
    start = time.perf_counter()
    for raw in patterns:
        normalise(raw)
        normalise(raw * 2)
    assert time.perf_counter() - start < 2.0
