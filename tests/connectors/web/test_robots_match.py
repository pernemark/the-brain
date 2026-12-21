"""Criterion 4: matching. RFC 9309 examples are labelled ``source: public, RFC 9309``."""

import random
import time

import pytest

from brain.connectors.web.robots_policy import Rules, parse
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api


def target(path_and_query: str) -> WebUrl:
    url = normalise(f"https://site.test{path_and_query}")
    assert isinstance(url, WebUrl)
    return url


def rules_of(*lines: str) -> Rules:
    return parse(("User-agent: *\n" + "\n".join(lines) + "\n").encode()).rules_for("brain")


def matched(pattern: str, path: str) -> bool:
    """Whether ``Disallow: pattern`` refuses ``path``."""
    return not rules_of(f"Disallow: {pattern}").allows(target(path))


# source: public, RFC 9309 section 5.2 (the table of path matches)
RFC_TABLE = [
    ("/fish", ["/fish", "/fish.html", "/fish/salmon.html", "/fishheads", "/fishheads/yummy.html",
               "/fish.php?id=anything"],
     ["/Fish.asp", "/catfish", "/?id=fish", "/desert/fish"]),
    ("/fish*", ["/fish", "/fish.html", "/fish/salmon.html", "/fishheads", "/fish.php?id=anything"],
     ["/Fish.asp", "/catfish", "/?id=fish"]),
    ("/fish/", ["/fish/", "/fish/?id=anything", "/fish/salmon.htm"],
     ["/fish", "/fish.html", "/Fish/Salmon.asp"]),
    ("/*.php", ["/filename.php", "/folder/filename.php", "/folder/filename.php?parameters",
                "/folder//filename.php", "/folder/anything.php"],
     ["/", "/windows.PHP"]),
    ("/*.php$", ["/filename.php", "/folder/filename.php"],
     ["/filename.php?parameters", "/filename.php/", "/filename.php5", "/windows.PHP"]),
    ("/fish*.php", ["/fish.php", "/fishheads/catfish.php?parameters"], ["/Fish.PHP"]),
]  # fmt: skip


@pytest.mark.parametrize(("pattern", "hits", "misses"), RFC_TABLE, ids=[r[0] for r in RFC_TABLE])
def test_rfc_9309_matching_table(pattern: str, hits: list[str], misses: list[str]) -> None:
    for path in hits:
        assert matched(pattern, path), path
    for path in misses:
        assert not matched(pattern, path), path


# source: public, RFC 9309 section 2.2.2 (percent-encoding examples)
@pytest.mark.parametrize(
    ("pattern", "path"),
    [
        ("/foo/bar?baz=quz", "/foo/bar?baz=quz"),
        ("/foo/bar/\u30c4", "/foo/bar/%E3%83%84"),
        ("/foo/bar/%E3%83%84", "/foo/bar/%E3%83%84"),
        ("/foo/bar/%e3%83%84", "/foo/bar/%E3%83%84"),
        ("/foo/bar/%62%61%7A", "/foo/bar/baz"),
        ("/foo/bar/baz", "/foo/bar/%62%61%7A"),
    ],
)
def test_percent_encoding_examples(pattern: str, path: str) -> None:
    assert matched(pattern, path)


def test_a_percent_escape_of_a_reserved_character_stays_distinct() -> None:
    assert not matched("/a/b", "/a%2Fb")
    assert matched("/a%2fb", "/a%2Fb")


def test_the_query_is_part_of_the_target() -> None:
    assert matched("/page?id=1", "/page?id=1&x=2")
    assert not matched("/page?id=1", "/page?id=2")
    assert matched("/*?id=", "/a/b?id=7")
    assert not matched("/*?id=", "/a/b")
    assert not matched("/page$", "/page?x=1")
    assert matched("/page$", "/page")


def test_dollar_anchors_only_at_the_end() -> None:
    assert matched("/a$b", "/a$b")
    assert not matched("/a$b", "/a")
    assert not matched("/a$b", "/ab")
    assert matched("/a$b$", "/a$b")
    assert not matched("/a$b$", "/a$bc")
    assert matched("/a*$", "/a/anything")
    assert not matched("/*a$", "/a/b")


def test_star_matches_any_sequence_including_the_empty_one() -> None:
    assert matched("/a*b", "/ab")
    assert matched("/a*b", "/aXXXb")
    assert not matched("/a*b", "/aXXX")
    assert matched("*", "/x")
    assert matched("*/x", "/y/x")
    assert matched("/a**b", "/ab")
    assert not matched("/a*", "/b")


def test_the_longest_pattern_decides() -> None:
    rules = rules_of("Disallow: /docs/", "Allow: /docs/public/", "Disallow: /docs/public/secret")
    assert not rules.allows(target("/docs/x"))
    assert rules.allows(target("/docs/public/x"))
    assert not rules.allows(target("/docs/public/secret/x"))
    first_wins_would_say = rules_of("Allow: /a", "Disallow: /a/b")
    assert not first_wins_would_say.allows(target("/a/b"))


def test_equal_length_allow_wins() -> None:
    rules = rules_of("Disallow: /page", "Allow: /page")
    assert rules.allows(target("/page"))
    both = rules_of("Allow: /p*", "Disallow: /*g")
    assert both.allows(target("/pg"))


def test_longest_match_across_combined_groups() -> None:
    file = parse(b"User-agent: brain\nDisallow: /a\n\nUser-agent: brain\nAllow: /a/b\n")
    rules = file.rules_for("brain")
    assert rules.allows(target("/a/b/c"))
    assert not rules.allows(target("/a/x"))


def test_no_matching_rule_means_allowed() -> None:
    assert rules_of("Disallow: /a").allows(target("/b"))
    assert rules_of().allows(target("/"))


def test_robots_txt_is_always_allowed() -> None:
    assert rules_of("Disallow: /").allows(target("/robots.txt"))
    assert not rules_of("Disallow: /").allows(target("/x"))
    assert rules_of("Disallow: /robots").allows(target("/robots.txt"))


def test_the_url_must_be_a_weburl() -> None:
    with pytest.raises(connector_api.InvalidValue):
        rules_of("Disallow: /").allows("https://site.test/")  # type: ignore[arg-type]


def test_a_pathological_pattern_finishes_quickly() -> None:
    rules = rules_of("Disallow: /" + "*a" * 1000 + "$")
    url = target("/" + "a" * 2000 + "b")
    started = time.perf_counter()
    assert rules.allows(url)  # the pattern needs a final "a" and the target ends in "b"
    assert time.perf_counter() - started < 0.5
    ends_in_a = target("/" + "a" * 2000)
    started = time.perf_counter()
    assert not rules.allows(ends_in_a)
    assert time.perf_counter() - started < 0.5
    many = rules_of(*[f"Disallow: /{'*a' * 200}b{n}" for n in range(200)])
    started = time.perf_counter()
    assert many.allows(target("/" + "a" * 2000))
    assert time.perf_counter() - started < 0.5


def reference(pattern: str, text: str) -> bool:
    """A slow reference: try every way to split ``text`` among the pieces of ``pattern``."""
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern

    def go(p: int, t: int) -> bool:
        if p == len(body):
            return t == len(text) if anchored else True
        if body[p] == "*":
            return any(go(p + 1, k) for k in range(t, len(text) + 1))
        return t < len(text) and text[t] == body[p] and go(p + 1, t + 1)

    return go(0, 0)


def test_matching_agrees_with_a_slow_reference() -> None:
    rng = random.Random(20261223)
    pattern_chars = "ab/*$?"
    text_chars = "ab/?$"
    for _ in range(5000):
        pattern = rng.choice("/*") + "".join(
            rng.choice(pattern_chars) for _ in range(rng.randint(0, 7))
        )
        path = "/" + "".join(rng.choice(text_chars) for _ in range(rng.randint(0, 9)))
        url = normalise(f"https://site.test{path}")
        if not isinstance(url, WebUrl):
            continue
        file = parse(f"User-agent: *\nDisallow: {pattern}\n".encode())
        rules = file.rules_for("brain")
        shown = url.path if url.query is None else f"{url.path}?{url.query}"
        if not rules.disallow:
            continue
        expected = not reference(rules.disallow[0], shown) or url.path == "/robots.txt"
        assert rules.allows(url) is expected, (pattern, shown)
