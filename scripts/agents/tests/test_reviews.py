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
