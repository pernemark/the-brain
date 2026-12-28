import pytest
from reviews import PR, merge_blockers, merge_warnings
from verdicts import Comment

HEAD = "c" * 40
MODELS = {"Agent": "sonnet"}
CRITICAL = {"Agent": "opus"}
GREEN = {"ci": "success", "pr-title": "success"}


def pr(*bodies: str, checks=GREEN, **kw) -> PR:
    kw.setdefault("body", "Part of #20")
    return PR(1, HEAD, "m01-1-x", key="M01-1", comments=[Comment(b, "me") for b in bodies], checks=dict(checks), **kw)


AGENT = f"Agent review (Sonnet): PASS {HEAD}"
ARCH = f"Architect review (Opus): PASS {HEAD}"
SEC = f"Security review (Opus): PASS {HEAD}"


def test_open_gate():
    assert merge_blockers(pr(AGENT, ARCH), MODELS) == []


def test_one_agent_pass_is_enough():
    assert merge_blockers(pr(AGENT), MODELS) == []
    assert merge_blockers(pr(ARCH, SEC), MODELS)  # neither title stands in for the review


def test_security_critical_needs_the_review_from_opus():
    assert merge_blockers(pr(AGENT, ARCH, SEC), CRITICAL)
    assert merge_blockers(pr(AGENT.replace("Sonnet", "Opus")), CRITICAL) == []


@pytest.mark.parametrize("kind", ["Agent", "Security", "Architect"])
def test_a_fail_under_any_title_blocks(kind):
    assert merge_blockers(pr(AGENT, f"{kind} review (Opus): FAIL {HEAD}"), MODELS)


def test_pass_from_the_wrong_model_is_no_review():
    assert merge_blockers(pr(f"Agent review (Haiku): PASS {HEAD}", ARCH), MODELS)


def test_model_name_is_compared_case_insensitively():
    assert merge_blockers(pr(AGENT.replace("Sonnet", "SONNET"), ARCH), MODELS) == []


def test_red_or_missing_check_blocks():
    assert merge_blockers(pr(AGENT, ARCH, checks={"ci": "success"}), MODELS)
    assert merge_blockers(pr(AGENT, ARCH, checks={**GREEN, "ci": "failure"}), MODELS)


@pytest.mark.parametrize("name", ["ci", "pr-title"])
def test_a_cancelled_required_check_blocks(name):
    # A superseded run of `ci.yml` is cancelled (M12-39): that is never green.
    cancelled = pr(AGENT, ARCH, checks={**GREEN, name: "cancelled"})
    assert cancelled.checks_state() == "red"
    assert merge_blockers(cancelled, MODELS) == [
        f"required check `{name}` is cancelled at the head"
    ]


def test_untrusted_author_pass_does_not_count():
    p = pr(AGENT, ARCH)
    p.trusted_authors = frozenset({"someone-else"})
    assert merge_blockers(p, MODELS)


def test_draft_wrong_base_and_unkeyed_branch_block():
    assert merge_blockers(pr(AGENT, ARCH, draft=True), MODELS)
    assert merge_blockers(pr(AGENT, ARCH, base="dev"), MODELS)
    p = pr(AGENT, ARCH)
    p.key = None
    assert merge_blockers(p, MODELS)


def test_an_item_already_merged_by_another_pull_request_blocks():
    out = merge_blockers(pr(AGENT, ARCH), MODELS, frozenset({"M01-1"}))
    assert any("already merged" in b for b in out)
    assert merge_blockers(pr(AGENT, ARCH), MODELS, frozenset({"M01-2"})) == []


def _closed(ref, body=None, merged_at="2026-01-01T00:00:00Z", title=None):
    return {"head": {"ref": ref}, "body": body, "merged_at": merged_at, "title": title}


def test_merged_scan_requires_merged_at():
    from ghstate import merged_keys

    pulls = [_closed("m02-3-store", merged_at=None), _closed("m02-4-queue")]
    assert merged_keys(pulls) == {"M02-4"}


def test_merged_scan_reads_the_body_key_for_a_keyless_branch():
    from ghstate import merged_keys

    pulls = [_closed("claude/boot", "Work item: M01-0"), _closed("claude/x", "no key"),
             _closed("claude/y", "Work item: M01-1\nWork item: M01-2")]
    assert merged_keys(pulls) == {"M01-0"}
    assert merged_keys([_closed("claude/z", "Work item: M01-5", merged_at=None)]) == set()


def blockers_for(body: str, item_issue: int | None = 20, number: int = 1) -> list[str]:
    p = pr(AGENT, ARCH, body=body, repo="o/r")
    p.number = number
    return merge_blockers(p, MODELS, item_issue=item_issue)


def test_a_body_without_an_issue_reference_blocks():
    out = blockers_for("Work item: M01-1\nNothing linked")
    assert any("references no issue" in b for b in out)
    assert blockers_for("") and blockers_for("see PR #1 only")  # the PR's own number is no issue


def test_part_of_the_items_issue_opens_the_gate():
    assert blockers_for("Part of #20") == []
    assert blockers_for("Refs GH-20") == []
    assert blockers_for("Part of o/r#20") == []
    assert blockers_for("Closes https://github.com/o/r/issues/20") == []


def test_closing_another_issue_blocks_but_mentioning_it_does_not():
    assert any("closes another issue" in b for b in blockers_for("Closes #20\nFixes #7"))
    assert any("closes another issue" in b for b in blockers_for("Resolves: #7"))
    assert blockers_for("Closes #20\nRelated to #7") == []


def test_other_repositories_are_ignored_for_the_rule():
    assert any("references no issue" in b for b in blockers_for("Closes other/repo#20"))
    assert blockers_for("Part of #20\nCloses other/repo#7") == []


def test_referencing_only_another_issue_warns_without_blocking():
    p = pr(AGENT, ARCH, body="Part of #7")
    assert merge_blockers(p, MODELS, item_issue=20) == []
    assert merge_warnings(p, 20) == ["references #7 but not the item's issue #20"]
    assert merge_warnings(pr(AGENT, ARCH, body="Closes #20"), 20) == []
    assert merge_warnings(pr(AGENT, ARCH, body="Part of #20, #7"), 20) == []


def test_without_an_item_issue_only_the_no_reference_rule_applies():
    assert merge_blockers(pr(AGENT, ARCH, body="Closes #9"), MODELS) == []
    assert merge_blockers(pr(AGENT, ARCH, body=""), MODELS)


# M02-17: a merged work-file pull request (the Architect's `prepare` step) merges acceptance
# criteria only; counting it as the item merged let the scheduler skip the item and start its
# dependants, and made the gate block the item's real pull request.
def test_merged_work_file_pull_request_does_not_mark_its_items_merged():
    from ghstate import merged_keys

    work_files = ["m04-11-work-files", "m09-1-work-files", "m12-1-m12-10-work-files", "M04-3-M04-12-work-files"]
    assert merged_keys([_closed(ref, "Part of #1") for ref in work_files]) == set()


def test_merged_code_pull_request_still_marks_its_item_merged():
    from ghstate import merged_keys

    pulls = [_closed("m04-11-work-files"), _closed("m04-11-fix-x"), _closed("m02-11-amend-work-files"),
             _closed("m04-12-work-files-loader")]
    # M02-11 is a bookkeeping item whose own deliverable is docs, so its docs branch merges it.
    assert merged_keys(pulls, frozenset({"M02-11"})) == {"M04-11", "M02-11", "M04-12"}


def test_work_file_branch_is_recognised_exactly():
    from agentlib import is_work_files_branch

    assert is_work_files_branch("m05-2-work-files")
    assert is_work_files_branch("m10-2-m11-1-work-files")
    for ref in ("m05-2-fix-x", "m02-11-amend-work-files", "m05-2-work-files-x", "claude/m05-2-work-files", "work-files"):
        assert not is_work_files_branch(ref), ref


# A docs pull request that names an item (branch key or `Work item:` line) does not merge it:
# PRs #212, #211 and #182 made the scheduler skip M05-4 and M05-8 and the gate block M04-4.
def test_merged_docs_pull_requests_do_not_mark_their_items_merged():
    from ghstate import merged_keys

    pulls = [
        _closed("claude/work-m05-4-2700612556", "Work item: M05-4\nPart of #65",
                title="docs(work): acceptance criteria for M05-4 GitHub files and commits"),
        _closed("claude/work-m05-8-826ecc6f", "Work item: M05-8\nPart of #69",
                title="docs(work): acceptance criteria for M05-8 GitHub pull request and issue text"),
        _closed("m04-4-memory-amendment-work-files", "Part of #55",
                title="docs(work): M04-4 memory budget ruling after measurement"),
    ]
    assert merged_keys(pulls) == set()
    assert merged_keys(pulls, frozenset({"M02-11"})) == set()


IMPLEMENTATION_TYPES = ("feat", "fix", "test", "refactor", "perf", "build", "ci", "chore")


def test_docs_pull_is_recognised_by_title_or_work_files_branch():
    from agentlib import is_docs_pull

    for ref in ("m04-4-memory-amendment-work-files", "m04-4-work-files", "m05-4-a-b-work-files"):
        assert is_docs_pull(ref, None), ref
        assert is_docs_pull(ref, "docs(work): x"), ref
    for title in ("docs(work): a", "docs(status): b", "docs(adr): c", "docs: d", "Docs(Work): e", "docs!: f"):
        for ref in ("m05-4-files", "claude/work-m05-4-x", "claude/impl"):
            assert is_docs_pull(ref, title), (ref, title)
    for ref, title in (("m05-4-files", "docs(api): reference"), ("claude/work-m05-4-x", None),
                       ("claude/docs-x", "update"), ("m04-4-work-files-x", None), ("claude/workaround", None)):
        assert not is_docs_pull(ref, title), (ref, title)


# Review of #219: the title type wins over the branch, so an implementation pull request on a
# work-, docs- or prep-looking branch still merges its item (no double start, the gate still blocks).
def test_implementation_title_counts_on_every_docs_looking_branch():
    from agentlib import is_docs_pull
    from ghstate import merged_keys

    branches = ("claude/work-m05-4-2700612556", "claude/docs-m05-4", "claude/prep-m05-4",
                "m05-4-memory-amendment-work-files")
    for ref in branches:
        for kind in IMPLEMENTATION_TYPES:
            title = f"{kind}(connector/github): files and commits"
            assert not is_docs_pull(ref, title), (ref, title)
            assert merged_keys([_closed(ref, "Work item: M05-4\nCloses #65", title=title)]) == {"M05-4"}, (ref, kind)
            assert merged_keys([_closed(ref, "Work item: M05-4", title=f"{kind}: x")]) == {"M05-4"}, (ref, kind)


def test_implementation_pull_requests_still_mark_their_items_merged():
    from ghstate import merged_keys

    pulls = [
        _closed("claude/impl-x", "Work item: M05-4\nCloses #65", title="feat(connector/github): files"),
        _closed("m05-8-pr-text", "Closes #69", title="fix(connector/github): pull request text"),
        _closed("m04-4-web-crawl", "Closes #55", title="feat(web): web connector"),
        _closed("m09-11-x", "Closes #1", title="test(relationships): leak suite"),
    ]
    assert merged_keys(pulls) == {"M05-4", "M05-8", "M04-4", "M09-11"}


def test_a_docs_item_is_merged_by_its_docs_pull_request():
    from ghstate import merged_keys

    pull = _closed("m02-14-split-m02-12", "Closes #137", title="docs(work): split M02-12 into three core items")
    assert merged_keys([pull], frozenset({"M02-14"})) == {"M02-14"}
    assert merged_keys([pull]) == set()
    # An exact work-file branch never merges an item, docs item or not (unchanged).
    assert merged_keys([_closed("m02-14-work-files", title="docs(work): x")], frozenset({"M02-14"})) == set()


def test_load_merged_wires_the_docs_items_from_the_work_items(monkeypatch):
    import ghstate

    closed = [_closed("m02-14-split-m02-12", "Closes #137", title="docs(work): split M02-12 into three core items"),
              _closed("claude/work-m05-4-x", "Work item: M05-4", title="docs(work): criteria for M05-4")]
    monkeypatch.setattr(ghstate, "pages", lambda *args, **kwargs: closed)
    assert ghstate.load_merged("o/r") == {"M02-14"}


def test_docs_items_are_read_from_the_work_items():
    from ghstate import docs_item_keys

    keys = docs_item_keys()
    assert {"M02-11", "M02-14"} <= keys
    assert not keys & {"M04-4", "M05-4", "M05-8"}


def _work_file_pr(*bodies: str) -> PR:
    return PR(1, HEAD, "m05-2-work-files", key="M05-2", comments=[Comment(b, "me") for b in bodies],
              checks=dict(GREEN), body="Part of #63")


def test_gate_accepts_an_open_work_file_pull_request():
    from agentlib import key_for_pull

    assert key_for_pull("m05-2-work-files", "Part of #63") == "M05-2"
    assert merge_blockers(_work_file_pr(AGENT, ARCH), MODELS, frozenset(), 63) == []
    assert merge_blockers(_work_file_pr(AGENT, ARCH), MODELS, frozenset({"M05-2"}), 63) == []
    assert merge_blockers(_work_file_pr(), MODELS, frozenset(), 63)  # the review is still required


def test_gate_still_blocks_a_second_code_pull_request_for_a_merged_item():
    p = PR(1, HEAD, "m05-2-again", key="M05-2", comments=[Comment(AGENT, "me"), Comment(ARCH, "me")],
           checks=dict(GREEN), body="Part of #63")
    assert any("already merged" in b for b in merge_blockers(p, MODELS, frozenset({"M05-2"}), 63))


def test_a_left_over_work_file_branch_does_not_mark_its_item_running(monkeypatch):
    import ghstate

    lists = {"pulls?state=open": [], "pulls?state=closed": [_closed("m04-11-work-files")],
             "branches": [{"name": "m04-11-work-files"}, {"name": "m04-12-worker"}]}
    monkeypatch.setattr(ghstate, "prepared_keys", lambda: set())
    monkeypatch.setattr(ghstate, "pages", lambda path, **_: next(v for k, v in lists.items() if k in path))
    state = ghstate.load_state("o/r")
    assert (state.merged, state.branches) == (set(), {"M04-12"})
