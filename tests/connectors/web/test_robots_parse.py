"""Criterion 2: parsing robots.txt. The RFC 9309 examples are labelled ``source: public, RFC 9309``;
every other input is synthetic."""

import random

import pytest

from brain.connectors.web import robots_policy
from brain.connectors.web.robots_policy import (
    MAX_ROBOTS_BYTES,
    MAX_ROBOTS_GROUPS,
    MAX_ROBOTS_RULES,
    MAX_ROBOTS_SITEMAPS,
    Group,
    RobotsFile,
    Rule,
    parse,
)
from brain.core import connector_api

# source: public, RFC 9309 section 5.1
RFC_EXAMPLE = b"""User-Agent: *
Disallow: *.gif$
Disallow: /example/
Allow: /publications/

User-Agent: foobot
Disallow:/
Allow:/example/page.html
Allow:/example/allowed.gif

User-Agent: barbot
User-Agent: bazbot
Disallow: /example/page.html

User-Agent: quxbot

Disallow:
"""


def test_rfc_9309_example_groups() -> None:
    file = parse(RFC_EXAMPLE)
    assert [g.agents for g in file.groups] == [
        ("*",),
        ("foobot",),
        ("barbot", "bazbot"),
        ("quxbot",),
    ]
    assert file.groups[0].rules == (
        Rule(False, "*.gif$"),
        Rule(False, "/example/"),
        Rule(True, "/publications/"),
    )
    assert file.groups[1].rules == (
        Rule(False, "/"),
        Rule(True, "/example/page.html"),
        Rule(True, "/example/allowed.gif"),
    )
    assert file.groups[3].rules == ()
    assert file.unusable is False


def test_comments_bom_line_ends_and_key_case() -> None:
    text = "\ufeffUSER-agent: A # the first\r\nDISALLOW: /x # not this\rAllow: /y\nCrawl-Delay: 2\n"
    file = parse(text.encode("utf-8"))
    assert file.groups == (Group(("a",), (Rule(False, "/x"), Rule(True, "/y")), 2.0),)


def test_only_one_bom_is_removed() -> None:
    file = parse("\ufeff\ufeffUser-agent: a\nDisallow: /x\n".encode())
    assert file.groups == ()  # the second BOM spoils the first key; nothing guessed


def test_lines_without_colon_and_unknown_keys_are_ignored() -> None:
    file = parse(b"User-agent: a\nDisalow: /x\nnonsense\nDisallow /y\nAllow: /z\n")
    assert file.groups == (Group(("a",), (Rule(True, "/z"),), None),)


def test_rule_before_any_group_is_ignored() -> None:
    file = parse(b"Disallow: /early\nCrawl-delay: 3\nUser-agent: a\nDisallow: /late\n")
    assert file.groups == (Group(("a",), (Rule(False, "/late"),), None),)


def test_crawl_delay_does_not_end_the_user_agent_run() -> None:
    file = parse(b"User-agent: a\nCrawl-delay: 4\nUser-agent: b\nDisallow: /x\n")
    assert file.groups == (Group(("a", "b"), (Rule(False, "/x"),), 4.0),)


def test_a_user_agent_after_a_rule_starts_a_new_group() -> None:
    file = parse(b"User-agent: a\nDisallow:\nUser-agent: b\nDisallow: /x\n")
    assert [g.agents for g in file.groups] == [("a",), ("b",)]


def test_empty_rule_and_values_that_do_not_start_with_slash_or_star() -> None:
    file = parse(b"User-agent: a\nDisallow:\nDisallow: x\nDisallow: ?q\nAllow: *y\nDisallow: /\n")
    assert file.groups[0].rules == (Rule(True, "*y"), Rule(False, "/"))


@pytest.mark.parametrize(
    ("value", "delay"),
    [
        ("10", 10.0),
        ("0.5", 0.5),
        ("0", 0.0),
        ("1.250", 1.25),
        ("+1", None),
        ("-1", None),
        ("1e3", None),
        ("inf", None),
        ("nan", None),
        ("", None),
        (".5", None),
        ("1.", None),
        ("1.2345", None),
        ("1,5", None),
        ("\u0661", None),  # an Arabic-Indic digit is not an ASCII digit
        ("1 2", None),
        ("9" * 10, None),
    ],
)
def test_crawl_delay_forms(value: str, delay: float | None) -> None:
    file = parse(f"User-agent: a\nCrawl-delay: {value}\n".encode())
    assert file.groups[0].delay == delay


def test_the_largest_crawl_delay_of_a_group_wins() -> None:
    file = parse(b"User-agent: a\nCrawl-delay: 5\nCrawl-delay: 2\n")
    assert file.groups[0].delay == 5.0


def test_pattern_is_normalised_like_a_path() -> None:
    file = parse(
        "User-agent: a\nDisallow: /a%2fb/%7Ex/ü*$\nDisallow: /p%zz\nAllow: /a$b$\n".encode()
    )
    patterns = [r.pattern for r in file.groups[0].rules]
    assert patterns == ["/a%2Fb/~x/%C3%BC*$", "/p%25zz", "/a$b$"]


def test_a_pattern_longer_than_a_url_can_be_is_dropped() -> None:
    file = parse(
        b"User-agent: a\nDisallow: /" + b"a" * 2048 + b"\nDisallow: /" + b"a" * 2047 + b"\n"
    )
    assert [len(r.pattern) for r in file.groups[0].rules] == [2048]
    kept = parse(b"User-agent: a\nDisallow: /" + b"*a" * 2047 + b"\n")
    assert [len(r.pattern) for r in kept.groups[0].rules] == [4095]  # 2048 characters without "*"
    star = parse(b"User-agent: a\nDisallow: /" + b"*a" * 2048 + b"\n")
    assert star.groups[0].rules == ()  # 2049 without "*": it can never match


def test_sitemap_lines_belong_to_no_group() -> None:
    file = parse(b"Sitemap: https://site.test/a.xml\nUser-agent: a\nSitemap: /b.xml\nSitemap:\n")
    assert file.sitemaps == ("https://site.test/a.xml", "/b.xml")
    assert len(file.groups) == 1


def test_sitemap_bound() -> None:
    lines = "".join(f"Sitemap: https://site.test/{n}.xml\n" for n in range(MAX_ROBOTS_SITEMAPS + 3))
    file = parse(lines.encode())
    assert len(file.sitemaps) == MAX_ROBOTS_SITEMAPS
    assert file.sitemaps_ignored == 3
    exact = parse("".join(lines.splitlines(True)[:MAX_ROBOTS_SITEMAPS]).encode())
    assert (len(exact.sitemaps), exact.sitemaps_ignored) == (MAX_ROBOTS_SITEMAPS, 0)


def groups_text(count: int) -> bytes:
    return b"".join(b"User-agent: g%d\nDisallow: /x\n" % n for n in range(count))


def test_group_bound() -> None:
    assert not parse(groups_text(MAX_ROBOTS_GROUPS)).unusable
    assert len(parse(groups_text(MAX_ROBOTS_GROUPS)).groups) == MAX_ROBOTS_GROUPS
    over = parse(groups_text(MAX_ROBOTS_GROUPS + 1))
    assert over == RobotsFile.unusable_file()
    assert over.unusable is True


def test_rule_bound() -> None:
    def rules(count: int) -> bytes:
        return b"User-agent: a\n" + b"".join(b"Disallow: /%d\n" % n for n in range(count))

    assert len(parse(rules(MAX_ROBOTS_RULES)).groups[0].rules) == MAX_ROBOTS_RULES
    assert parse(rules(MAX_ROBOTS_RULES + 1)).unusable is True


def test_rules_in_different_groups_count_together() -> None:
    half = MAX_ROBOTS_RULES // 2
    body = b"".join(
        b"User-agent: g%d\n" % g + b"".join(b"Disallow: /%d\n" % n for n in range(half + g))
        for g in range(2)
    )
    assert parse(body).unusable is True


def test_size_bound_and_types() -> None:
    assert parse(b"x" * MAX_ROBOTS_BYTES) == RobotsFile()
    with pytest.raises(connector_api.InvalidValue):
        parse(b"x" * (MAX_ROBOTS_BYTES + 1))
    for bad in ("text", bytearray(b"x"), None, 3):
        with pytest.raises(connector_api.InvalidValue):
            parse(bad)  # type: ignore[arg-type]


def test_hostile_bytes() -> None:
    for content in (
        b"\xff\xfe\x00User-agent: a\nDisallow: /x\n",
        b"User-agent: a\nDisallow: /\x00x\n",
        b"User-agent: a\nDisallow: /\xed\xa0\x80\n",  # a lone surrogate encoded as UTF-8
        b"User-agent: \xc3\x28\nDisallow: /y\n",
        b"\x00" * 1000,
    ):
        assert isinstance(parse(content), RobotsFile)
    file = parse(b"User-agent: a\nDisallow: /\x00x\n")
    assert file.groups[0].rules == (Rule(False, "/%00x"),)


def test_random_bytes_never_raise() -> None:
    rng = random.Random(20261222)
    pieces = [b"User-agent:", b"Disallow:", b"Allow:", b"Crawl-delay:", b"Sitemap:", b"#", b"\r\n"]
    for _ in range(2500):
        size = rng.randint(0, 4096)
        if rng.random() < 0.5:
            blob = bytes(rng.randrange(256) for _ in range(size))
        else:
            blob = b"".join(
                rng.choice(pieces) + bytes(rng.randrange(256) for _ in range(rng.randint(0, 8)))
                for _ in range(size // 12)
            )
        parsed = parse(blob)
        assert type(parsed.unusable) is bool
        parsed.rules_for("brain")


def test_the_module_has_the_documented_bounds() -> None:
    assert (MAX_ROBOTS_BYTES, MAX_ROBOTS_GROUPS, MAX_ROBOTS_RULES, MAX_ROBOTS_SITEMAPS) == (
        512 * 1024,
        1000,
        20_000,
        100,
    )
    assert robots_policy.product_token("brain/1.2.3") == "brain"
