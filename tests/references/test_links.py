"""Relative links, wiki links, paths and issues (M09-3 criteria 4 to 6). Synthetic text."""

from __future__ import annotations

import pytest

from tests.references.support import parse_text, targets

KEYS = frozenset({"ABC", "PROJ_X"})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[a](docs/x.md#s)", "rel:docs/x.md"),
        ("[a](../y.md)", "rel:../y.md"),
        ("[a](y.md?v=1#top)", "rel:y.md?v=1"),
        ("![img](pics/a.png)", "rel:pics/a.png"),
        ("[a]: docs/x.md", "rel:docs/x.md"),
        ('<a href="docs/x.md#s">', "rel:docs/x.md"),
        ("[[ Release  plan ]]", "wiki:Release plan"),
        ("[[Page|label]]", "wiki:Page"),
        ("[[Cafe\u0301]]", "wiki:Caf\u00e9"),
        ("[[a\tb  c]]", "wiki:a b c"),
        ("`docs/work/M09-1.md`", "path:docs/work/M09-1.md"),
        ("`src/brain/core/db.py`", "path:src/brain/core/db.py"),
        ("`a/b.tar`", "path:a/b.tar"),
        ("`a/.gitignore`", "path:a/.gitignore"),
        ("ABC-123", "issue:ABC-123"),
        ("see (ABC-7)", "issue:ABC-7"),
        ("PROJ_X-999999999", "issue:PROJ_X-999999999"),
        ("Owner/Repo#12", "github:owner/repo#12"),
        ("fix o/r.js#7 now", "github:o/r.js#7"),
    ],
)
def test_taken(text: str, expected: str) -> None:
    assert targets(text, KEYS) == [expected]
    assert parse_text(text, KEYS).dropped == ()


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("[a](#top)", "fragment_only"),
        ("[a](//example.org/x)", "scheme"),
        ("[[]]", "invalid"),
        ("[[  ]]", "invalid"),
        ("[[a\nb]]", "invalid"),
        ("[[[[x]]]]", "invalid"),
        ("[[a]b]]", "invalid"),
        ("[[|label]]", "invalid"),
        ("[[" + "a" * 3000 + "]]", "invalid"),
    ],
)
def test_dropped(text: str, reason: str) -> None:
    parsed = parse_text(text, KEYS)
    assert parsed.references == ()
    assert parsed.dropped == ((reason, 1),)


@pytest.mark.parametrize(
    "text",
    [
        "[a]()",
        "`/etc/x.conf`",
        "`a/../b.py`",
        "`./a/b.py`",
        "`a//b.py`",
        "`make test`",
        "`a/b`",
        "`a/b.`",
        "`a/b.toolongextension`",
        "`a b/c.py`",
        "`a/b ü.py`",
        "`" + "a/" * 300 + "b.py`",
        "`x`",
        "``",
        "``a/b.py``",
        "ABC-0123",
        "XABC-1",
        "abc-1",
        "ABC-",
        "ABC-1234567890",
        "UTF-8 and SHA-256 and ISO-8601",
        "owner/..#1",
        "owner/.#1",
        "a/b#0",
        "a/b#01",
        "a/b#1234567890",
        "xa/b#1x",
    ],
)
def test_not_a_reference_and_not_counted(text: str) -> None:
    parsed = parse_text(text, KEYS)
    assert parsed.references == ()
    assert parsed.dropped == ()


def test_issue_keys_need_a_known_project() -> None:
    assert targets("ABC-123") == []
    assert targets("ABC-123", frozenset({"ABC"})) == ["issue:ABC-123"]
    assert targets("ABC-123", frozenset({"XYZ"})) == []
    assert targets("UTF-8 SHA-256 ABC-1", frozenset({"ABC"})) == ["issue:ABC-1"]


def test_owner_may_hold_one_character_and_hyphens() -> None:
    assert targets("a-b/c#5") == ["github:a-b/c#5"]
    assert targets("-a/c#5") == []


def test_urls_do_not_become_github_issues() -> None:
    assert targets("https://example.org/o/r#12") == ["url:https://example.org/o/r"]


def test_a_path_in_prose_is_not_a_path() -> None:
    assert targets("see docs/work/M09-1.md for details") == []


def test_relative_link_with_a_control_character_is_dropped() -> None:
    assert parse_text("[a](x\x01y)").dropped == (("invalid", 1),)
    assert parse_text("[a](" + "x" * 2100 + ")").dropped == (("too_long", 1),)
