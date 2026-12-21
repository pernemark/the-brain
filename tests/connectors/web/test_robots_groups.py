"""Criterion 3: choosing the groups for the crawler's product token (synthetic files)."""

import pytest

from brain.connectors.web.robots_policy import RobotsFile, Rules, parse, product_token
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api


def allowed(rules: Rules, path: str) -> bool:
    url = normalise(f"https://site.test{path}")
    assert isinstance(url, WebUrl)
    return rules.allows(url)


def test_product_token() -> None:
    assert product_token("brain/1.2.3") == "brain"
    assert product_token("Brain_Bot-2 (+https://site.test/about)") == "brain_bot-"
    assert product_token("/brain") == ""
    assert product_token("") == ""


def test_a_specific_group_beats_the_star_group() -> None:
    rules = parse(b"User-agent: *\nDisallow: /a\n\nUser-agent: brain\nDisallow: /b\n").rules_for(
        "brain"
    )
    assert allowed(rules, "/a")
    assert not allowed(rules, "/b")


def test_the_star_group_applies_when_no_group_matches() -> None:
    rules = parse(b"User-agent: *\nDisallow: /a\n\nUser-agent: other\nDisallow: /b\n").rules_for(
        "brain"
    )
    assert not allowed(rules, "/a")
    assert allowed(rules, "/b")


def test_two_specific_groups_are_combined() -> None:
    rules = parse(
        b"User-agent: brain\nDisallow: /a\n\nUser-agent: other\nDisallow: /x\n\n"
        b"User-agent: Brain\nDisallow: /b\n"
    ).rules_for("brain")
    assert not allowed(rules, "/a")
    assert not allowed(rules, "/b")
    assert allowed(rules, "/x")


def test_two_star_groups_are_combined() -> None:
    rules = parse(b"User-agent: *\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\n").rules_for(
        "brain"
    )
    assert not allowed(rules, "/a")
    assert not allowed(rules, "/b")


def test_a_group_naming_both_the_token_and_star_counts_as_specific() -> None:
    rules = parse(
        b"User-agent: *\nUser-agent: brain\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\n"
    )
    chosen = rules.rules_for("brain")
    assert not allowed(chosen, "/a")
    assert allowed(chosen, "/b")


@pytest.mark.parametrize(
    ("line", "matches"),
    [
        ("User-agent: BRAIN", True),
        ("User-agent: Brain/2.0", True),
        ("User-agent: brain # the crawler", True),
        ("User-agent: brain 2.0", True),
        ("User-agent: brainy", False),
        ("User-agent: bra", False),
        ("User-agent: brain-extra", False),
        ("User-agent: xbrain", False),
    ],
)
def test_token_matching(line: str, matches: bool) -> None:
    rules = parse(f"{line}\nDisallow: /a\n".encode()).rules_for("brain")
    assert allowed(rules, "/a") is not matches


def test_an_empty_token_matches_only_star_groups() -> None:
    file = parse(b"User-agent: /x\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\n")
    rules = file.rules_for("")
    assert allowed(rules, "/a")
    assert not allowed(rules, "/b")


def test_no_groups_at_all_disallows_nothing() -> None:
    rules = parse(b"Sitemap: https://site.test/s.xml\n").rules_for("brain")
    assert allowed(rules, "/anything")
    assert rules.delay is None


def test_neither_specific_nor_star_disallows_nothing() -> None:
    assert allowed(parse(b"User-agent: other\nDisallow: /\n").rules_for("brain"), "/a")


def test_the_largest_delay_of_the_chosen_groups() -> None:
    file = parse(
        b"User-agent: brain\nCrawl-delay: 2\nDisallow: /a\n\n"
        b"User-agent: brain\nCrawl-delay: 7\nDisallow: /b\n\n"
        b"User-agent: *\nCrawl-delay: 99\nDisallow: /c\n"
    )
    assert file.rules_for("brain").delay == 7.0
    assert file.rules_for("zed").delay == 99.0
    assert parse(b"User-agent: *\nDisallow: /\n").rules_for("brain").delay is None


def test_an_unusable_file_disallows_everything_even_robots_txt() -> None:
    rules = RobotsFile.unusable_file().rules_for("brain")
    assert not allowed(rules, "/")
    assert not allowed(rules, "/robots.txt")


def test_token_must_be_a_string() -> None:
    with pytest.raises(connector_api.InvalidValue):
        RobotsFile().rules_for(3)  # type: ignore[arg-type]
