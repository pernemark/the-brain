"""Criterion 7 of M04-4: ``html_policy.parse_page``. Every page here is synthetic.

The adversarial inputs are 4 MiB each, generated in the test. The time bound (``TIME_BOUND``,
measured without tracing) and the memory bound (``MEMORY_BOUND``, peak traced memory under
``tracemalloc``) are stated here; on the pinned Python each input takes at most about 2.5 s.
"""

from __future__ import annotations

import time
import tracemalloc

import pytest

from brain.connectors.web import url_policy
from brain.connectors.web.html_policy import (
    MAX_HTML_BYTES,
    MAX_LINKS_PER_PAGE,
    MAX_TAG_CHARS,
    PageFacts,
    directive_flags,
    parse_page,
)
from brain.core import connector_api

TOKEN = "brain"
TIME_BOUND = 5.0  # seconds per 4 MiB input, on CI
MEMORY_BOUND = 64 * 1024 * 1024  # bytes of peak traced memory per 4 MiB input
SIZE = 4 * 1024 * 1024


def facts(body: str | bytes, charset: str | None = "utf-8") -> PageFacts:
    data = body.encode("utf-8") if isinstance(body, str) else body
    return parse_page(data, charset, TOKEN)


def test_constants() -> None:
    assert MAX_HTML_BYTES == 4 * 1024 * 1024
    assert MAX_LINKS_PER_PAGE == 5000


def test_relative_and_absolute_links_in_document_order() -> None:
    page = facts(
        '<a href="/one">1</a><p><a href="two">2</a></p>'
        '<map><area href="https://other.test/three"></map><a href="../four?x=1#f">4</a>'
    )
    assert page.links == ("/one", "two", "https://other.test/three", "../four?x=1#f")
    assert page.links_truncated is False


def test_anchors_without_href_and_other_tags_are_not_links() -> None:
    page = facts('<a name="x">a</a><link href="/style"><img src="/i"><a href>e</a><a href="">f</a>')
    assert page.links == ("",)


def test_javascript_and_mailto_hrefs_are_kept_raw_and_refused_later() -> None:
    page = facts('<a href="javascript:alert(1)">j</a><a href="mailto:x@site.test">m</a>')
    assert page.links == ("javascript:alert(1)", "mailto:x@site.test")
    base = url_policy.normalise("https://site.test/")
    assert isinstance(base, url_policy.WebUrl)
    for href in page.links:
        assert not isinstance(url_policy.normalise(href, base=base), url_policy.WebUrl)


def test_entities_in_an_href_are_decoded() -> None:
    page = facts('<a href="/a?x=1&amp;y=2">x</a><a href="/b&#x2F;c">y</a><a href="/&lt;d">z</a>')
    assert page.links == ("/a?x=1&y=2", "/b/c", "/<d")


def test_the_first_base_href_only() -> None:
    page = facts('<base target="_top"><base href="/docs/"><base href="https://other.test/">')
    assert page.base is None or page.base == "/docs/"
    assert facts('<base href="/docs/"><base href="/else/">').base == "/docs/"
    assert facts("<p>no base</p>").base is None


def test_title_with_entities_and_newlines() -> None:
    page = facts("<title>A &amp; B\n  &lt;C&gt; &#x263A;</title><title>second</title>")
    assert page.title == "A & B\n  <C> \u263a"


def test_no_title_and_empty_title() -> None:
    assert facts("<p>x</p>").title is None
    assert facts("<title></title>").title == ""


def test_title_is_bounded() -> None:
    page = facts("<title>" + "x" * (5 * connector_api.MAX_TITLE_BYTES) + "</title>")
    assert page.title is not None
    assert len(page.title) == 4 * connector_api.MAX_TITLE_BYTES


@pytest.mark.parametrize(
    ("head", "noindex", "nofollow"),
    [
        ('<meta name="robots" content="noindex">', True, False),
        ('<meta name="ROBOTS" content=" NoIndex , NoFollow ">', True, True),
        ('<meta name="robots" content="none">', True, True),
        ('<meta name="robots" content="nofollow">', False, True),
        ('<meta name="brain" content="noindex">', True, False),
        ('<meta name="Brain" content="nofollow">', False, True),
        ('<meta name="otherbot" content="noindex, nofollow">', False, False),
        ('<meta name="robots" content="index, follow">', False, False),
        ('<meta name="robots" content="noindexing">', False, False),
        ('<meta name="robots">', False, False),
        ('<meta content="noindex">', False, False),
        ('<meta name="robots" content="all"><meta name="robots" content="noindex">', True, False),
    ],
)
def test_meta_robots_variants(head: str, noindex: bool, nofollow: bool) -> None:
    page = facts(f"<html><head>{head}</head><body></body></html>")
    assert (page.noindex, page.nofollow) == (noindex, nofollow)
    assert type(page.noindex) is bool
    assert type(page.nofollow) is bool


def test_directive_flags() -> None:
    assert directive_flags([]) == (False, False)
    assert directive_flags(["none"]) == (True, True)
    assert directive_flags(["noindex", "nofollow"]) == (True, True)


def test_invalid_utf8_is_replaced() -> None:
    page = parse_page(b'<title>A\xff\xfeB</title><a href="/x\xc3">l</a>', "utf-8", TOKEN)
    assert page.title == "A\ufffd\ufffdB"
    assert page.links == ("/x\ufffd",)


def test_a_declared_utf16_charset_is_read_as_utf8() -> None:
    page = parse_page('<title>caf\u00e9</title><a href="/a">a</a>'.encode(), "utf-16", TOKEN)
    assert page.title == "caf\u00e9"
    assert page.links == ("/a",)


@pytest.mark.parametrize(
    ("charset", "expected"),
    [
        ("latin-1", "caf\u00e9"),
        ("ISO-8859-1", "caf\u00e9"),
        ("windows-1252", "caf\u00e9"),
        ("ascii", "caf\ufffd"),
        (None, "caf\ufffd"),
        ("no-such-charset", "caf\ufffd"),
        ("shift_jis", "caf\ufffd"),
    ],
)
def test_charsets(charset: str | None, expected: str) -> None:
    assert parse_page(b"<title>caf\xe9</title>", charset, TOKEN).title == expected


def test_the_link_cap_at_5000_and_5001() -> None:
    at_cap = facts('<a href="/x">x</a>' * MAX_LINKS_PER_PAGE)
    assert len(at_cap.links) == MAX_LINKS_PER_PAGE
    assert at_cap.links_truncated is False
    past = facts('<a href="/x">x</a>' * (MAX_LINKS_PER_PAGE + 1))
    assert len(past.links) == MAX_LINKS_PER_PAGE
    assert past.links_truncated is True


def test_a_body_over_4_mib_is_cut() -> None:
    head = b'<a href="/first">f</a>'
    filler = b"x" * (MAX_HTML_BYTES - len(head))
    exact = parse_page(head + filler, "utf-8", TOKEN)
    assert exact.links == ("/first",)
    assert exact.links_truncated is False
    over = parse_page(head + filler + b'<a href="/late">l</a>', "utf-8", TOKEN)
    assert over.links == ("/first",)
    assert over.links_truncated is True


@pytest.mark.parametrize("extra", [0, 1])
def test_the_last_byte_read_is_byte_max_html_bytes(extra: int) -> None:
    tail = b'<a href="/last">'
    body = b"x" * (MAX_HTML_BYTES - len(tail) + extra) + tail
    page = parse_page(body, "utf-8", TOKEN)
    assert page.links == (("/last",) if extra == 0 else ())
    assert page.links_truncated is (extra == 1)


def test_a_tag_within_the_window_is_read() -> None:
    long_href = "/" + "p" * (MAX_TAG_CHARS - 40)
    page = facts(f'<a href="{long_href}">x</a>' + "y" * (2 * MAX_TAG_CHARS) + '<a href="/b">b</a>')
    assert page.links == (long_href, "/b")
    assert page.links_truncated is False


def test_a_tag_longer_than_the_window_is_skipped() -> None:
    long_value = "v" * (2 * MAX_TAG_CHARS)
    page = facts(f'<a href="/a" data-x="{long_value}">x</a><a href="/b">b</a>' + "y" * 100)
    assert page.links == ("/b",)
    assert page.links_truncated is True


def tag_of(length: int, end: bool = False) -> str:
    """A start (or end) tag of exactly ``length`` characters, ``<`` to ``>`` included."""
    if end:
        tag = "</a" + " " * (length - 4) + ">"
    else:
        head = '<a href="/'
        tag = head + "p" * (length - len(head) - 2) + '">'
    assert len(tag) == length
    return tag


@pytest.mark.parametrize("extra", [0, 1])
def test_a_start_tag_at_the_window_and_one_character_longer(extra: int) -> None:
    """Amended criterion 7: a tag of exactly ``MAX_TAG_CHARS`` characters is parsed; one
    character longer is skipped up to its ``>`` and sets ``links_truncated``."""
    tag = tag_of(MAX_TAG_CHARS + extra)
    page = facts(tag + "x</a>" + "y" * (2 * MAX_TAG_CHARS) + '<a href="/b">b</a>')
    href = tag[len('<a href="') : -2]
    assert page.links == ((href, "/b") if extra == 0 else ("/b",))
    assert page.links_truncated is (extra == 1)


@pytest.mark.parametrize("extra", [0, 1])
def test_an_end_tag_at_the_window_and_one_character_longer(extra: int) -> None:
    tag = tag_of(MAX_TAG_CHARS + extra, end=True)
    page = facts('<a href="/a">a' + tag + "y" * (2 * MAX_TAG_CHARS) + '<a href="/b">b</a>')
    assert page.links == ("/a", "/b")
    assert page.links_truncated is (extra == 1)


def test_a_quoted_gt_past_the_window_ends_the_skip_and_what_follows_is_best_effort() -> None:
    """Security review of M04-4: a ``>`` inside a quoted attribute past the window ends the skip,
    so markup in the rest of that attribute is read as tags. The facts after a skipped tag are
    best-effort: a smuggled link is only a candidate (the crawl still applies scope, robots and
    the guarded fetch to it) and a forged ``noindex`` can only keep a page out, never let one in."""
    smuggled = '> <a href="https://far.test/smuggled">s</a><meta name="robots" content="noindex">'
    tag = "<a title='" + "p" * MAX_TAG_CHARS + smuggled + "'>x</a>"
    page = facts(tag + '<a href="/after">a</a>')
    assert page.links_truncated is True
    assert page.links == ("https://far.test/smuggled", "/after")
    assert page.noindex is True
    # the same attribute within the window is one tag: nothing is smuggled
    short = facts("<a title='" + smuggled + '\'>x</a><a href="/after">a</a>')
    assert short.links == ("/after",)
    assert short.noindex is False
    assert short.links_truncated is False


def test_facts_are_exact_and_frozen() -> None:
    page = facts("<a href='/x'>x</a>")
    with pytest.raises(AttributeError):
        page.noindex = True  # type: ignore[misc]
    with pytest.raises(connector_api.InvalidValue):
        PageFacts(["/x"], None, None, False, False, False)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        PageFacts((), None, None, 1, False, False)  # type: ignore[arg-type]


def test_arguments_are_checked() -> None:
    with pytest.raises(connector_api.InvalidValue):
        parse_page("<p>", "utf-8", TOKEN)  # type: ignore[arg-type]


def _adversarial() -> dict[str, bytes]:
    return {
        "unterminated comment": b"<!--" + b"a" * (SIZE - 4),
        "a href repeated": b"<a href=" * (SIZE // 8),
        "char reference start repeated": b"&#" * (SIZE // 2),
        "nested cdata": b"<![CDATA[" * (SIZE // 9),
        "unclosed tags": b"<div>" * 100_000 + b"x" * (SIZE - 500_000),
        "one 4 MiB attribute": b'<a href="' + b"a" * (SIZE - 12) + b'">',
        # further inputs: many attributes in one start or end tag, and many quoted links
        "many attributes": b"<a " + b"b " * ((SIZE - 3) // 2),
        "quoted closing brackets": b'<a x=">" ' * (SIZE // 9),
        "end tag attributes": b'</a x=">" ' * (SIZE // 10),
        "quoted links": b'<a href="x">' * (SIZE // 12),
        "unterminated title": b"<title>" + b"t" * (SIZE - 7),
    }


@pytest.mark.parametrize("name", list(_adversarial()))
def test_adversarial_input_is_linear_in_time(name: str) -> None:
    data = _adversarial()[name]
    assert SIZE - 16 <= len(data) <= SIZE
    started = time.perf_counter()
    page = parse_page(data, "utf-8", TOKEN)
    elapsed = time.perf_counter() - started
    assert type(page) is PageFacts
    assert elapsed < TIME_BOUND, (name, elapsed)


@pytest.mark.parametrize("name", [name for name in _adversarial() if name != "quoted links"])
def test_adversarial_input_is_bounded_in_memory(name: str) -> None:
    data = _adversarial()[name]
    tracemalloc.start()
    try:
        page = parse_page(data, "utf-8", TOKEN)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert type(page) is PageFacts
    assert peak < MEMORY_BOUND, (name, peak)
