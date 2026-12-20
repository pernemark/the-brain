from verdicts import Comment, parse_verdicts

HEAD = "a" * 40
OLD = "b" * 40


def verdicts(body: str, head: str = HEAD):
    return parse_verdicts(Comment(body, "x"), head)


def test_strict_pass_counts():
    (v,) = verdicts(f"Agent review (Sonnet): PASS {HEAD}\nlooks right")
    assert v.passed and v.kind == "Agent" and v.model == "Sonnet"


def test_pass_for_another_head_is_ignored():
    assert verdicts(f"Agent review (Sonnet): PASS {OLD}") == []


def test_short_sha_or_decoration_is_not_a_pass():
    assert verdicts(f"Agent review (Sonnet): PASS {HEAD[:12]}") == []
    assert verdicts(f"> Agent review (Sonnet): PASS {HEAD}") == []
    assert verdicts(f"**Agent review (Sonnet): PASS {HEAD}**") == []


def test_fail_names_the_head():
    (v,) = verdicts(f"Security review (Opus): FAIL {HEAD}\n- blocking")
    assert not v.passed and v.kind == "Security"


def test_fail_obfuscations_still_block():
    assert not verdicts(f"Agent review (Sonnet): &#70;AIL {HEAD}")[0].passed
    assert not verdicts(f"Agent review (Sonnet): F\u200bAIL {HEAD}")[0].passed
    assert not verdicts(f"architect-review: fails at {HEAD[:9]}")[0].passed


def test_fail_for_an_older_head_is_ignored():
    assert verdicts(f"Agent review (Sonnet): FAIL {OLD}") == []


def test_pass_that_mentions_failing_tests_at_the_head_blocks():
    found = verdicts(f"Agent review (Sonnet): PASS {HEAD}\nno failing tests at {HEAD[:10]}")
    assert any(not v.passed for v in found)
