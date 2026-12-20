"""Parsing of issue references in a pull request body (scripts/agents/issues.py)."""

import pytest

from issues import CLOSES_OTHER, NO_REFERENCE, Ref, check, references

REPO = "o/r"


def refs(body, **kw):
    kw.setdefault("repo", REPO)
    return references(body, **kw)


def test_every_reference_form_is_found():
    assert refs("Part of #12") == [Ref(12, False)]
    assert refs("Part of GH-12") == [Ref(12, False)]
    assert refs("gh-12") == [Ref(12, False)]
    assert refs("Part of o/r#12") == [Ref(12, False)]
    assert refs("Part of O/R#12") == [Ref(12, False)]  # repository names are case-insensitive
    assert refs("See https://github.com/o/r/issues/12.") == [Ref(12, False)]
    assert refs("(#12)") == [Ref(12, False)]
    assert refs("#12, #13") == [Ref(12, False), Ref(13, False)]


@pytest.mark.parametrize(
    "word", ["Close", "Closes", "Closed", "Fix", "Fixes", "Fixed", "Resolve", "Resolves", "Resolved", "closes", "FIXES"]
)
def test_closing_keywords(word):
    assert refs(f"{word} #5") == [Ref(5, True)]
    assert refs(f"{word}: #5") == [Ref(5, True)]
    assert refs(f"{word} o/r#5") == [Ref(5, True)]
    assert refs(f"{word} https://github.com/o/r/issues/5") == [Ref(5, True)]
    assert refs(f"{word} GH-5") == [Ref(5, True)]


def test_other_wording_is_not_closing():
    for text in ("Part of #5", "Refs #5", "Related to #5", "Closing #5", "Closes the loop with #5", "Fixes\n#5", "#5"):
        assert refs(text) == [Ref(5, False)], text


def test_closes_inside_a_word_is_not_a_keyword():
    for text in ("Disclosed #5", "Prefixes #5", "enclosed #5", "unfixed #5", "Resolvers #5"):
        assert refs(text) == [Ref(5, False)], text


def test_false_friends_are_not_references():
    for text in (
        "#12abc",
        "#abc",
        "#",
        "a#12",
        "word#12",
        "&#123;",
        "GH-12abc",
        "GH12",
        "xGH-12",
        "o/r#12abc",
        "color #fff",
        "see #1a2b3c",
        "https://github.com/o/r/pull/12",
        "https://example.com/o/r/issues/12",
        "path/to/#12",
    ):
        assert refs(text) == [], text


def test_other_repositories_are_ignored():
    assert refs("Closes other/repo#5") == []
    assert refs("Closes https://github.com/other/repo/issues/5") == []
    assert refs("Closes o/rr#5 and o2/r#5") == []
    assert refs("Closes other/repo#5\nPart of #6") == [Ref(6, False)]


def test_without_a_repository_qualified_references_are_other_repositories():
    assert references("Part of o/r#5\nPart of #6") == [Ref(6, False)]


def test_own_pull_request_number_is_no_reference():
    assert refs("This is #7", own_number=7) == []
    assert refs("Closes #7\nPart of #8", own_number=7) == [Ref(8, False)]
    assert refs("o/r#7", own_number=7) == []


def test_one_entry_per_issue_and_any_closing_mention_closes():
    assert refs("Part of #5. Also Closes #5") == [Ref(5, True)]
    assert refs("Closes #5, part of #5") == [Ref(5, True)]
    assert refs("#5 #5") == [Ref(5, False)]


def test_code_blocks_count_like_any_other_text():
    assert refs("```\nPart of #5\n```") == [Ref(5, False)]


def test_empty_bodies():
    assert refs(None) == [] and refs("") == []


def test_check_no_reference_is_a_problem():
    got = check("Work item: M01-6", 20, REPO, 3)
    assert got.problem == NO_REFERENCE and got.warning is None and got.refs == ()


def test_check_closes_another_issue_is_a_problem():
    got = check("Closes #20\nFixes #7", 20, REPO, 3)
    assert got.problem == CLOSES_OTHER and got.closing == (20, 7)
    assert check("Closes #7", 20, REPO, 3).problem == CLOSES_OTHER


def test_check_part_of_or_closes_the_items_issue_is_clean():
    for body in ("Part of #20", "Closes #20", "Closes #20\nRefs #7"):
        got = check(body, 20, REPO, 3)
        assert (got.problem, got.warning) == (None, None), body


def test_check_only_other_issues_warns():
    got = check("Part of #7, #8", 20, REPO, 3)
    assert got.problem is None
    assert got.warning == "references #7, #8 but not the item's issue #20"


def test_check_without_an_item_issue_only_needs_some_reference():
    assert check("Closes #7", None, REPO, 3).problem is None
    assert check("Closes #7", 0, REPO, 3).warning is None
    assert check("", None, REPO, 3).problem == NO_REFERENCE


def test_the_template_asks_for_a_reference_but_unfilled_is_no_reference():
    from agentlib import ROOT

    template = (ROOT / ".github" / "pull_request_template.md").read_text()
    assert "Closes #" in template and "Part of #" in template
    assert references(template, repo=REPO) == []  # an unfilled template cannot merge


def test_the_docs_state_the_rule():
    from agentlib import ROOT

    for name in ("AGENTS.md", "docs/agents.md", ".claude/agents/developer.md", ".claude/commands/orchestrate.md"):
        text = (ROOT / name).read_text()
        assert "Part of #" in text or "Part of #N" in text, name
