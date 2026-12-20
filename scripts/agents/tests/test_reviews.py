from reviews import PR, merge_blockers
from verdicts import Comment

HEAD = "c" * 40
MODELS = {"Agent": "sonnet", "Security": "opus", "Architect": "opus"}
GREEN = {"ci": "success", "pr-title": "success"}


def pr(*bodies: str, checks=GREEN, **kw) -> PR:
    return PR(1, HEAD, "m01-1-x", key="M01-1", comments=[Comment(b, "me") for b in bodies], checks=dict(checks), **kw)


AGENT = f"Agent review (Sonnet): PASS {HEAD}"
ARCH = f"Architect review (Opus): PASS {HEAD}"
SEC = f"Security review (Opus): PASS {HEAD}"


def test_open_gate():
    assert merge_blockers(pr(AGENT, ARCH), False, MODELS) == []


def test_security_critical_needs_security_pass():
    assert merge_blockers(pr(AGENT, ARCH), True, MODELS)
    assert merge_blockers(pr(AGENT, ARCH, SEC), True, MODELS) == []


def test_pass_from_the_wrong_model_is_no_review():
    assert merge_blockers(pr(f"Agent review (Haiku): PASS {HEAD}", ARCH), False, MODELS)


def test_model_name_is_compared_case_insensitively():
    assert merge_blockers(pr(AGENT.replace("Sonnet", "SONNET"), ARCH), False, MODELS) == []


def test_red_or_missing_check_blocks():
    assert merge_blockers(pr(AGENT, ARCH, checks={"ci": "success"}), False, MODELS)
    assert merge_blockers(pr(AGENT, ARCH, checks={**GREEN, "ci": "failure"}), False, MODELS)


def test_any_fail_blocks_even_beside_passes():
    assert merge_blockers(pr(AGENT, ARCH, f"Security review (Opus): FAIL {HEAD}"), False, MODELS)


def test_untrusted_author_pass_does_not_count():
    p = pr(AGENT, ARCH)
    p.trusted_authors = frozenset({"someone-else"})
    assert merge_blockers(p, False, MODELS)


def test_draft_wrong_base_and_unkeyed_branch_block():
    assert merge_blockers(pr(AGENT, ARCH, draft=True), False, MODELS)
    assert merge_blockers(pr(AGENT, ARCH, base="dev"), False, MODELS)
    p = pr(AGENT, ARCH)
    p.key = None
    assert merge_blockers(p, False, MODELS)


def test_an_item_already_merged_by_another_pull_request_blocks():
    out = merge_blockers(pr(AGENT, ARCH), False, MODELS, frozenset({"M01-1"}))
    assert any("already merged" in b for b in out)
    assert merge_blockers(pr(AGENT, ARCH), False, MODELS, frozenset({"M01-2"})) == []


def _closed(ref, body=None, merged_at="2026-01-01T00:00:00Z"):
    return {"head": {"ref": ref}, "body": body, "merged_at": merged_at}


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
