from agentlib import Config, Item, Role
from ghstate import State, checks_from_runs
from reviews import PR
from schedule import plan
from touched import Changes
from verdicts import Comment

HEAD = "d" * 40


def config(**kw) -> Config:
    items = {
        "M01-1": Item("M01-1", "infra", "t1", shared=("pyproject.toml",), issue=11),
        "M01-2": Item("M01-2", "core", "t2", depends=("M01-1",), shared=("pyproject.toml",), issue=12),
        "M01-3": Item("M01-3", "docs", "t3", issue=13),
        "M02-1": Item("M02-1", "docs", "t4", depends=("M01",), issue=14),
        "M01-4": Item("M01-4", "permissions", "sec", depends=("M01-1",), security_critical=True, issue=15),
    }
    return Config(
        milestones=("M01",),
        roles={
            "developer": Role("sonnet", 3, "opus"),
            "reviewer": Role("sonnet", 2, "opus"),
            "security-reviewer": Role("opus"),
            "architect": Role("opus"),
        },
        lanes={"infra": (".github/",), "core": ("src/",), "docs": ("docs/",), "permissions": ("src/brain/permissions/",)},
        shared=("pyproject.toml",),
        held_until_merge=("pyproject.toml",),
        concurrent=(),
        items=items,
    )


def pr(key="M01-1", *bodies, checks=None, number=1, body="Part of #11"):
    return PR(number, HEAD, key.lower() + "-x", key=key, body=body, changes=Changes(),
              comments=[Comment(b, "me") for b in bodies],
              checks={"ci": "success", "pr-title": "success"} if checks is None else checks)


def prepared(*keys):
    return set(keys)


def test_prepare_comes_before_start():
    out = plan(config(), State(), None)
    assert "prepare M01-1 model=opus" in out
    assert not any(l.startswith("start") for l in out)


def test_start_when_prepared_and_deps_met():
    out = plan(config(), State(prepared=prepared("M01-1", "M01-3")), None)
    assert any(l.startswith("start M01-1 model=sonnet lane=infra") for l in out)
    assert any(l.startswith("start M01-3") for l in out)


def test_dependent_item_waits_for_merge():
    out = plan(config(), State(prepared=prepared("M01-2")), None)
    assert not any("M01-2" in l and l.startswith("start") for l in out)
    merged = plan(config(), State(merged={"M01-1"}, prepared=prepared("M01-2")), None)
    assert any(l.startswith("start M01-2") for l in merged)


def test_out_of_scope_milestone_never_starts():
    out = plan(config(), State(merged={"M01-1", "M01-2", "M01-3", "M01-4"}, prepared=prepared("M02-1")), None)
    assert out == ["nothing to start"]


def test_security_critical_item_gets_the_stronger_model():
    out = plan(config(), State(merged={"M01-1"}, prepared=prepared("M01-4")), None)
    assert any(l.startswith("start M01-4 model=opus") for l in out)


def test_shared_file_held_by_a_running_item_blocks_a_start():
    cfg = config()
    cfg.items["M01-3"] = Item("M01-3", "docs", "t3", shared=("pyproject.toml",))
    ready = State(branches={"M01-1"}, prepared=prepared("M01-3"))  # M01-1 running, no PR yet
    assert not any(l.startswith("start M01-3") for l in plan(cfg, ready, None))
    with_pr = State(open_prs=[pr("M01-1")], prepared=prepared("M01-3"))  # held until merge
    assert not any(l.startswith("start M01-3") for l in plan(cfg, with_pr, None))
    cfg.held_until_merge = ()  # once its PR is open, a non-held file is free again
    assert any(l.startswith("start M01-3") for l in plan(cfg, with_pr, None))


def test_review_then_integration_then_merge():
    p = pr()
    assert any(l.startswith("review PR#1") for l in plan(config(), State(open_prs=[p]), None))
    p = pr("M01-1", f"Agent review (Sonnet): PASS {HEAD}")
    assert any(l.startswith("integration-review") for l in plan(config(), State(open_prs=[p]), None))
    p = pr("M01-1", f"Agent review (Sonnet): PASS {HEAD}", f"Architect review (Opus): PASS {HEAD}")
    assert any(l.startswith("merge PR#1") for l in plan(config(), State(open_prs=[p]), None))


def test_security_critical_needs_both_reviews_before_integration():
    out = plan(config(), State(open_prs=[pr("M01-4")]), None)
    assert any(l.startswith("review") for l in out) and any(l.startswith("security-review") for l in out)
    assert not any(l.startswith("integration-review") for l in out)


def test_fail_sends_the_pr_back_to_its_developer():
    p = pr("M01-1", f"Agent review (Sonnet): FAIL {HEAD}\n- blocking")
    assert any(l.startswith("fix PR#1") for l in plan(config(), State(open_prs=[p]), None))


def test_red_ci_is_fixed_and_pending_ci_waits():
    red = pr(checks={"ci": "failure", "pr-title": "success"})
    assert any(l.startswith("fix") for l in plan(config(), State(open_prs=[red]), None))
    pending = pr(checks={})
    assert any(l.startswith("wait PR#1") for l in plan(config(), State(open_prs=[pending]), None))


def test_unavailable_model_is_reported_not_substituted():
    out = plan(config(), State(prepared=prepared("M01-1")), {"haiku"})
    assert "waiting M01-1 model sonnet unavailable" in out


def test_owner_gate_is_reported_and_blocks():
    cfg = config()
    cfg.items["M01-3"] = Item("M01-3", "docs", "t3", owner_gate="pick a licence")
    out = plan(cfg, State(prepared=prepared("M01-3")), None)
    assert "waiting M01-3 owner gate: pick a licence" in out


def test_lane_of_a_failing_pr_starts_nothing_new():
    failing = pr("M01-3", f"Agent review (Sonnet): FAIL {HEAD}")
    out = plan(config(), State(open_prs=[failing], merged={"M01-1"}, prepared=prepared("M02-1")), None)
    assert not any(l.startswith("start") and "lane=docs" in l for l in out)


def test_check_runs_use_only_github_actions_and_latest_attempt():
    runs = [
        {"id": 1, "name": "ci", "status": "completed", "conclusion": "failure", "app": {"slug": "github-actions"}},
        {"id": 2, "name": "ci", "status": "completed", "conclusion": "success", "app": {"slug": "github-actions"}},
        {"id": 3, "name": "pr-title", "status": "in_progress", "conclusion": None, "app": {"slug": "github-actions"}},
        {"id": 9, "name": "ci", "status": "completed", "conclusion": "failure", "app": {"slug": "other"}},
    ]
    assert checks_from_runs(runs) == {"ci": "success", "pr-title": "pending"}


def test_overlapping_lanes_do_not_start_together_but_disjoint_lanes_do():
    from dataclasses import replace

    items = {
        "M01-1": Item("M01-1", "core", "a"),
        "M01-2": Item("M01-2", "core", "same lane as M01-1"),
        "M01-3": Item("M01-3", "permissions", "path is a prefix-child of core's"),
        "M01-4": Item("M01-4", "docs", "disjoint"),
    }
    cfg = replace(config(), items=items)
    out = plan(cfg, State(prepared=prepared(*items)), None)
    started = [l.split()[1] for l in out if l.startswith("start")]
    assert started == ["M01-1", "M01-4"]



def test_start_line_carries_the_items_issue():
    out = plan(config(), State(prepared=prepared("M01-1", "M01-3")), None)
    assert any(l.startswith("start M01-1 ") and l.endswith(" issue=#11") for l in out)
    assert any(l.startswith("start M01-3 ") and l.endswith(" issue=#13") for l in out)


def test_pr_without_an_issue_reference_is_fixed_before_any_review():
    out = plan(config(), State(open_prs=[pr(body="Work item: M01-1")]), None)
    fix = [l for l in out if l.startswith("fix PR#1")]
    assert fix and "reason=no issue reference" in fix[0] and "no new commit needed" in fix[0]
    assert not any(l.startswith(("review", "integration-review", "merge")) for l in out)
    pending = pr(body="", checks={})  # even while CI is pending
    assert any(l.startswith("fix PR#1") for l in plan(config(), State(open_prs=[pending]), None))
    assert not any(l.startswith("fix") for l in plan(config(), State(open_prs=[pr()]), None))


def test_fix_reason_names_both_a_failure_and_the_missing_reference():
    p = pr("M01-1", f"Agent review (Sonnet): FAIL {HEAD}", body="")
    line = next(l for l in plan(config(), State(open_prs=[p]), None) if l.startswith("fix"))
    assert "reason=review FAIL; no issue reference" in line


def test_pr_that_closes_another_issue_is_sent_back_to_its_developer():
    out = plan(config(), State(open_prs=[pr(body="Closes #11\nFixes #9")]), None)
    assert any(l.startswith("fix PR#1") and "closes another issue" in l for l in out)


def test_merge_line_carries_warnings_for_a_pr_that_references_another_issue():
    both = (f"Agent review (Sonnet): PASS {HEAD}", f"Architect review (Opus): PASS {HEAD}")
    lines = plan(config(), State(open_prs=[pr("M01-1", *both, body="Part of #9")]), None)
    merge = next(l for l in lines if l.startswith("merge PR#1"))
    assert "warning=" in merge and "#9" in merge
    clean = plan(config(), State(open_prs=[pr("M01-1", *both)]), None)
    assert next(l for l in clean if l.startswith("merge PR#1")) == f"merge PR#1 M01-1 sha={HEAD}"
