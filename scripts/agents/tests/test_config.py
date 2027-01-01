"""The agent configuration is consistent with itself and with the role files."""

import os
import re
from pathlib import Path

import pytest

from agentlib import KEY, ROOT, key_for_pull, key_from_branch, lanes_overlap, load
from merge_gate import merge_args

config = load()


def test_role_files_carry_the_model_of_models_toml():
    for role, spec in config.roles.items():
        path = ROOT / ".claude" / "agents" / f"{role}.md"
        if not path.exists():
            continue  # the orchestrator is the main session, not a role file
        model = re.search(r"^model: (\w+)$", path.read_text(), re.M)
        assert model and model[1] == spec.model, role


def test_every_role_with_a_file_is_configured():
    for path in (ROOT / ".claude" / "agents").glob("*.md"):
        assert path.stem in config.roles, path.stem


def test_item_keys_are_wellformed_and_in_known_milestones():
    for key, item in config.items.items():
        assert KEY.match(key), key
        assert item.lane in config.lanes, key


def test_every_item_milestone_is_in_scope():
    # The owner widened [scope] to M01-M12 (M02-13) and asked for M13 (M13-1); narrowing it while
    # items exist must fail here.
    assert config.milestones == tuple(f"M{n:02d}" for n in range(1, 14))
    for key, item in config.items.items():
        assert item.milestone in config.milestones, key


def test_dependencies_exist_and_have_no_cycles():
    for item in config.items.values():
        for dep in item.depends:
            assert dep in config.items or any(i.milestone == dep for i in config.items.values()), (item.key, dep)
    done: set[str] = set()
    remaining = dict(config.items)
    while remaining:
        ready = [k for k, i in remaining.items() if config.dependencies(i) <= done]
        assert ready, f"dependency cycle among {sorted(remaining)}"
        done.update(ready)
        for k in ready:
            del remaining[k]


def test_declared_shared_files_are_listed_shared_or_concurrent():
    allowed = set(config.shared) | set(config.concurrent)
    for item in config.items.values():
        for f in item.shared:
            assert f in allowed, (item.key, f)


def test_held_and_concurrent_files_are_shared_and_disjoint():
    assert set(config.held_until_merge) <= set(config.shared)
    assert not set(config.concurrent) & set(config.shared)


def test_security_critical_items_are_built_by_sonnet_and_reviewed_by_opus():
    assert config.model_for("developer", True) == "sonnet"
    assert config.verdict_models(True) == {"Agent": "opus"}
    assert config.verdict_models(False) == {"Agent": "sonnet"}


# The security-critical items of M04 to M13 (M02-13): each makes or enforces an access decision or
# supplies the permission evidence it is made from, handles credentials, is a trust boundary for
# untrusted input, or is a leak suite (AGENTS.md). The set is pinned both ways: dropping a flag or
# adding one is a deliberate change to this list. M12-10 was added on 2026-12-21 by its prepare
# (docs/work/M12-10.md): it changes the run identity at the API edge. M04-4 was added on
# 2026-12-21 by its prepare (docs/work/M04-4.md): its permissions() supplies `public` evidence.
# M12-5 moved its flag to M12-12 on 2026-12-21 by its prepare (docs/work/M12-5.md): M12-12 holds
# the retired state the evaluator reads; M12-5 is the operator's command over it.
# M05-4 was added on 2026-12-21 by its prepare (docs/work/M05-4.md): its permissions() picks the
# repository whose evidence each file and commit gets, and it turns the token into the Git
# credential.
# M05-9 was added on 2026-12-21 (docs/work/M05-9.md): the Git mirror store is a trust boundary.
# M05-10 was added on 2026-12-22 (docs/work/M05-4.md, amendment M05-9): it adopts M05-9 in M05-4.
# M12-14 was added on 2026-12-22 by M12-13's prepare (docs/work/M12-14.md): it changes a leak
# suite's test (rule d).
# M12-13 was added on 2026-12-22 by its prepare (docs/work/M12-13.md, decision 7): its hold keeps
# a retired collection's items from being moved into a live collection by sync or reconcile.
# M04-16 was added on 2026-12-22 (docs/work/M04-16.md): the operator allow-list of local roots is
# the trust boundary between a source configuration and the worker host's filesystem.
# M08-10 was flagged on 2026-12-22 by its prepare (docs/work/M08-10.md): rule (c), spool file
# names become indexer command arguments, and the spool's mode and mounts decide shown text.
# M10-11 was added flagged on 2026-12-22 (docs/work/M10-11.md): rule (a), it decides which
# revision of an asset a caller may see.
# On 2026-12-22 M04-10 was narrowed to its merged part A (local roots, still rule (c)) and its
# parts B to E became M04-20 (docs/work/M04-20.md; rules (a), (b), (c)). Added flagged the same day:
# M04-21 (rule (c), bind mounts inside the share root), M05-14 (rule (c), the Git mirror store's
# `refs/brain/synced`) and M08-11 (rule (b), OpenSearch credentials). M05-15 and M08-12 are not
# flagged (their work files say why).
# Added flagged on 2026-12-22: M05-16 (docs/work/M05-16.md, rule (a): the repository key decides
# whether permissions() is read after a visibility change) and M12-15 (docs/work/M12-15.md, rule
# (a): the stored collection decides whether an item is retired). M09-13 is not flagged.
# M05-17 and M05-18 too (PR #342 reviews, rule (a)): a returned item's key, and the repository's
# evidence bound to its revision.
# M13-2 to M13-7 were added flagged on 2026-12-22 (docs/work/M13-plan.md): entered credentials and
# the operator token (rule (b)), and the operator endpoints and source removal (rule (a)). M13-9, the
# page split out of M13-7, takes both secrets from the operator (rule (b)). M13-10 (a CI shard) is not
# flagged, nor is M13-14 (the shard map).
# Added flagged on 2026-12-23, all rule (a): M04-24 (which evidence a file keeps), M04-25 (cached
# directory facts are part of the evidence), M05-19 and M05-20 (how repositories are observed as
# gone, and the inventory their evidence comes from) and M12-16 (a skipped deletion leaves an item
# visible). M07-9, M07-10, M08-13 and M12-17 and M12-18 are not flagged.
# M04-23 was flagged the same day by its prepare (docs/work/M04-23.md), rule (a): the cause of its
# failing tests is in the read of a directory's permission evidence.
# Added flagged the same day from recorded follow-ups, all rule (a): M05-21 to M05-23 (GitHub's
# permission evidence and which repositories stay visible), M08-16 (the set-based visibility read)
# and M12-20 (when a failed read replaces evidence). M08-14, M08-15 and M13-11 are not.
# M12-6 was flagged the same day by its prepare (docs/work/M12-6.md), rule (a): it writes the deletion
# mark and the evidence of retired items (docs/work/M12-12.md, decision 6). M12-29, its blob part, split off on
# 2026-12-24, writes neither and is not flagged.
# On 2026-12-23 their prepare flagged M12-3 (rule (a): an unfiltered read for operators only) and M12-19
# (rule (b): the readiness check sends the OpenSearch password). Added flagged, rule (b): M08-17 and
# M08-18 (the Compose stack's OpenSearch credential, and the role of the platform's user). M12-21 is not
# flagged. M12-22 was flagged the same day by its prepare (docs/work/M12-22.md), rule (a): its new fetch
# can delete an item or replace its evidence.
# M09-14 was flagged on 2026-12-23 by an Architect ruling during its implementation
# (docs/work/M09-14.md, amendment on the log guard), rule (d): it changes a leak suite's test.
# Added flagged the same day from recorded follow-ups: M06-9 and M06-10 (rule (a): when a failed permission
# read counts as evidence), M12-23 (rule (a): which replayed item gets `error` evidence), M09-15 and M09-16
# (rule (d): both change M09-11's leak suite). M10-12, M10-13, M12-24 and M12-27 are not flagged.
# M12-25, the engine half of M12-20, was split off the same day and keeps its flag, rule (a).
# M12-26 was added flagged the same day, rule (a), as M12-22; M08-19 is not flagged.
# M12-28 was added flagged on 2026-12-24 from the PR #469 Security review, rule (a): which evidence is current.
# M04-26 and M04-27 were added flagged the same day from the PR #488 reviews, rule (a): when a file's
# evidence is read again. M07-11, M08-20, M12-30 and M12-31, added with them, are not flagged.
# M04-28 was added flagged on 2026-12-24 (docs/work/M04-28.md), rule (a): when cached facts of the evidence are
# kept. M12-32 to M12-34, added with it, are not flagged.
# M12-36, split out of M12-11, was added flagged the same day, rule (a), as M08-18: database privileges of each
# process. M09-17, M12-35 and M12-37, added with it, are not flagged.
# M12-40 (rule (b): which names a source's settings may refer to) and M12-43 (rule (a): how a directory's
# permission facts are read) were added flagged the same day. M12-38, M12-39, M12-41, M12-42 and M12-44 are not.
# M10-14 (rule (a): a route that gives stored content to a caller, as M10-4) was added flagged the same day.
# M07-12, M08-22 and M12-46, added with it, are not flagged.
# M12-47 and M12-48 (rule (a): which pages of a site are public), M12-49 (rule (a): which descriptors are
# evidence), M12-50 (rule (a): counts read without a filter, as M12-3) and M12-53 (rule (a): whether a page
# that a pass did not see stays visible) were added flagged the same day.
# M12-51 and M12-52, added with them, are not flagged. M08-23 was flagged on 2026-12-24 (rule (a): a warning
# that must not depend on a hidden repository), and M08-24 (rule (a): which repositories a search asks about)
# was added flagged. M12-54 (rule (b): which names are taken for a
# credential, as M12-40) and M12-55 (rule (a): which pages an exclude rule covers) were added flagged the same day.
# M12-59 (rule (a), as M12-55), M12-57 (when a lock that guards a stored credential ends), M12-62 (rule (b):
# which address a stored credential can reach) and M12-63 (rule (b): what is stored after a lock is lost) were added
# flagged the same day. M12-56 (when a run ends, as M10-13), M12-58,
# M12-60, M12-61, M12-64 (how a connection goes back to the pool), M12-65, M12-67
# and M08-25 are not flagged. M08-26 (rule (a): which repositories a search asks about) and M12-66 (rule (b):
# when a source's credentials are read) and M12-68 (rule (a), as M12-53) were added flagged the same day.
# M12-69 (rule (c), the check of what a connector lists) and M10-15 (rule (a), as M10-14) were added flagged on
# 2026-12-24. M07-13 and M12-70 are not flagged.
# M12-71, M12-72 and M12-73 (rules (a) and (c): the containment check of many files at once, and the evidence
# of many items in one call) and M12-75 and M12-76 (rule (a): withdrawn text that a late write or a late switch
# puts back) were added flagged the same day. M12-74, M12-78 and M12-79 are not flagged.
# M12-77 (rule (c): what a robots.txt can cost the worker) was added flagged the same day.
# M12-90 (rule (c), as M12-77: what an address of a crawled page can cost) and M12-91 (rule (a): the lock of the
# permission evidence) were added flagged on 2026-12-25, and M12-93 (rule (a), as M12-22: a new fetch can delete an
# item or replace its evidence). M12-92 is not flagged.
# M12-84 and M12-85 (rule (a): the decisions a restored database has lost, and who may read) likewise;
# M12-81 (rule (a): whether a deleted item that is listed again comes back) was added flagged on 2026-12-25;
# M12-82, M12-83, M12-86 to M12-89, M07-14, M08-27 and M10-16 are not flagged. M08-28 (rule (a): how the
# facts of a set are read) and M08-31 (rule (a), as M12-50, and when a purged text leaves the index) were added
# flagged the same day; M08-29 and M08-30 are not flagged.
# M13-12, the page fixes split out of M13-7, handles the typed token and credential, rule (b), and
# M13-8 mounts the operator token and the credential volume, rule (b), as M08-10.
# M13-13 looks for the entered credential in the running stack and tries it without a token, rule (d).
# M13-15 to M13-30 (operating over MCP, docs/work/M13-plan.md, part two) were added flagged on 2026-12-24: rules (a) to (d).
# M13-21 too: it gives the worker rights on the table of confirmations and does an action that needs one.
# M13-31 (the page's part of M13-28) and M13-33 (the tools of M13-21 and M13-22) were added flagged on 2026-12-25: rules (a) and (b).
# M13-34, M13-36 (rule (c): the edge of the operator MCP endpoint) and M13-35 (rule (a): it hides a source) likewise.
# M13-37 (rule (c): the edge of the readers' MCP endpoint) was added flagged on 2026-12-26; M12-94 is not flagged.
# M12-98 (rule (c): the edge of every listener, before the token) likewise; M12-101, the shard map, is not flagged.
# M10-17 (rule (a): which revision of an item a caller may read) was added flagged on 2026-12-26.
# M12-99, M05-24 and M12-100 (rule (a): for which content the evidence of an item counts) were added flagged on 2026-12-26.
# M10-18 (rule (a): what an answer tells of a place) likewise.
# M12-104 and M12-105 (rule (a): which names of a permission read count; rule (c): the directories above a file) likewise.
# M05-25, M05-26, M12-106 and M12-108 (rule (a): the revision that M05-24 compares, and what a citation tells of a commit) too.
# M12-102 (rule (c): the parser of every request before the token, and of every answer that is fetched) likewise,
# and M12-103 (rule (c): how requests wait for the operator's token file).
# M12-109 (rule (c): the accept queue of every listener, before the token) likewise.
# M07-16 and M07-17 (rule (c): untrusted Office files, and the network around them), M10-19 (rules (b) and (c): the
# callers' tokens) and M12-111 (rule (a): deletes a revision for good) were added flagged on 2026-12-28; M07-15 and M11-6 are not.
# M12-112 (rule (c): connections over a rate), M12-113 (rule (a): the stored collection) and M12-114 (rules (c) and (a): the Git
# mirror and the name of its history) were added flagged on 2026-12-29; M12-115 is not. M12-116 (rule (a): what waits for
# one question) was added flagged on 2026-12-29; M07-18 is not. M12-117 (rule (a): the value it is decided from) and
# M12-118 (rule (a): who sees the name of an item without text) were added flagged on 2026-12-29; M12-119 is not.
# M10-21 (rule (a): what the time of an answer says of hidden items) was added flagged on 2026-12-29.
# M06-11, M06-12, M06-14, M06-15, M06-19 (rule (a): the rights read from Jira Cloud and Confluence) and M06-12, M06-15, M06-17,
# M06-18 (rule (b): the credential) and M06-13, M06-16 (rule (b): where the settings review says that a credential goes, as M13-28)
# were added flagged on 2026-12-29; M06-20 and M06-21 are not.
# M06-22 (rule (a): what a listing leaves out), M06-23 (rule (b): how often a refused password is sent) and M12-123 (rule (a): a
# right that comes back) were added flagged on 2026-12-31; M12-120, M12-121 and M12-122 (after verify_hits, as M08-21) are not.
# M13-42 (rule (a): what a reading identity may be given) was added flagged on 2026-12-31; M12-124 to M12-126, M13-43 and M13-44 are not.
# M06-24 (which bytes are taken for a content), M07-19 (as M07-15) and M11-7 were added on 2026-12-31 and are not flagged.
# M12-127 (rule (a), as M12-116) was added flagged on 2027-01-01; M07-20, M12-128, M13-45 (names, no value, no decision) and M13-46 are not.
# M10-20 (rule (a), as M10-14: stored text by an id) was added flagged on 2026-12-29; M08-32, the order of verified hits, is not.
# M13-32, examples and a check for tests, is not flagged.
# M07-5 was flagged on 2026-12-23 by an Architect ruling during its implementation (docs/work/M07-5.md,
# amendment), rule (c): the child that parses untrusted Office files, with libraries that read XML themselves.
SECURITY_CRITICAL_FROM_M04 = {
    "M04-1", "M04-4", "M04-6", "M04-7", "M04-8", "M04-10", "M04-16", "M04-20", "M04-21",
    "M04-23", "M04-24", "M04-25", "M04-26", "M04-27", "M04-28", "M05-1",
    "M05-2", "M05-3", "M05-4", "M05-5", "M05-7", "M05-8", "M05-9", "M05-10", "M05-11", "M05-13",
    "M05-14", "M05-16", "M05-17", "M05-18",
    "M05-19", "M05-20", "M05-21", "M05-22", "M05-23", "M05-24", "M05-25", "M05-26", "M06-1", "M06-2", "M06-5", "M06-6", "M06-9", "M06-10", "M06-11", "M06-12", "M06-13", "M06-14", "M06-15", "M06-16", "M06-17", "M06-18", "M06-19", "M06-22", "M06-23", "M07-5", "M07-16", "M07-17", "M08-2", "M08-4", "M08-5", "M08-7",
    "M08-10", "M08-11", "M08-16", "M08-17", "M08-18", "M08-23", "M08-24", "M08-26", "M08-28", "M08-31", "M09-10", "M09-11", "M09-14", "M09-15", "M09-16", "M10-1", "M10-4",
    "M10-6", "M10-7", "M10-8", "M10-11", "M10-14", "M10-15", "M10-17", "M10-18", "M10-19", "M10-20", "M10-21", "M12-1", "M12-3", "M12-6", "M12-7", "M12-8", "M12-10", "M12-12", "M12-13",
    "M12-14", "M12-15", "M12-16", "M12-19", "M12-20", "M12-22", "M12-23", "M12-25", "M12-26", "M12-28", "M12-36", "M12-40", "M12-43",
    "M12-47", "M12-48", "M12-49", "M12-50", "M12-53", "M12-54", "M12-55", "M12-57", "M12-59", "M12-62", "M12-63", "M12-66", "M12-68", "M12-69", "M12-71", "M12-72", "M12-73", "M12-75", "M12-76", "M12-77", "M12-81", "M12-84", "M12-85", "M12-90", "M12-91", "M12-93", "M12-95", "M12-96", "M12-97", "M12-98", "M12-99", "M12-100", "M12-102", "M12-103", "M12-104", "M12-105", "M12-106", "M12-108", "M12-109", "M12-111", "M12-112", "M12-113", "M12-114", "M12-116", "M12-117", "M12-118", "M12-123", "M12-127", "M13-2", "M13-3", "M13-4", "M13-5", "M13-6", "M13-7", "M13-8", "M13-9",
    "M13-12", "M13-13",
    "M13-15", "M13-16", "M13-17", "M13-18", "M13-19", "M13-20", "M13-21", "M13-22",
    "M13-23", "M13-24", "M13-25", "M13-26", "M13-27", "M13-28", "M13-29", "M13-30",
    "M13-31", "M13-33", "M13-34", "M13-35", "M13-36", "M13-37", "M13-38", "M13-39",
    "M13-40", "M13-41", "M13-42",
}


def test_security_critical_flags_of_m04_to_m13_are_pinned():
    flagged = {k for k, i in config.items.items() if i.security_critical and int(k[1:3]) >= 4}
    assert flagged == SECURITY_CRITICAL_FROM_M04


def test_parallel_limits_are_the_owners():
    # Set by the owner (M02-13): 10 Developers in parallel.
    limits = {"developer": 10, "reviewer": 8, "architect": 4}
    assert {role: config.roles[role].parallel for role in limits} == limits


def test_worker_registries_are_held_until_merge():
    for path in ("src/brain/worker/registry.py", "src/brain/worker/connectors.py"):
        assert path in config.shared and path in config.held_until_merge, path


def test_lanes_overlap_rules():
    assert lanes_overlap(config, "core", "core")
    assert lanes_overlap(config, "cross", "docs")
    assert not lanes_overlap(config, "connector/web", "connector/github")
    assert not lanes_overlap(config, "core", "permissions")


def test_only_intended_lane_pairs_overlap():
    # `cross` overlaps everything; `docs` holds docs/agents.md (agents) and ADR 0003 (core, with
    # tests/test_architecture.py). Every other pair runs in parallel.
    intended = {frozenset({"docs", "agents"}), frozenset({"docs", "core"})}
    lanes = sorted(config.lanes)
    for i, first in enumerate(lanes):
        for second in lanes[i + 1 :]:
            if "cross" in (first, second) or frozenset({first, second}) in intended:
                continue
            assert not lanes_overlap(config, first, second), (first, second)


def test_branch_names_map_to_keys():
    assert key_from_branch("m02-3-content-store") == "M02-3"
    assert key_from_branch("claude/foo") is None


def test_no_forbidden_references_anywhere():
    """Terms in BRAIN_FORBIDDEN_TERMS (comma-separated, case-insensitive) appear nowhere in the tree."""
    terms = [x.strip() for x in os.environ.get("BRAIN_FORBIDDEN_TERMS", "").split(",") if x.strip()]
    if not terms:
        pytest.skip("BRAIN_FORBIDDEN_TERMS is not set")
    banned = re.compile("|".join(re.escape(x) for x in terms), re.I)
    for path in ROOT.rglob("*"):
        if ".git" in path.parts or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        assert not banned.search(text), path
        assert not banned.search(path.name), path


def test_every_shared_file_is_listed_in_agents_md():
    agents_md = (ROOT / "AGENTS.md").read_text()
    for f in config.shared:
        if f == "AGENTS.md":
            continue  # the list calls it "this file"
        assert f"`{f}`" in agents_md, f


def test_merge_is_a_squash_pinned_to_the_reviewed_head():
    args = merge_args("o/r", 7, "a" * 40)
    assert args[0] == "repos/o/r/pulls/7/merge"
    assert "merge_method=squash" in args
    assert f"sha={'a' * 40}" in args
    assert "-X" in args and args[args.index("-X") + 1] == "PUT"



def test_body_line_supplies_the_key_only_when_the_branch_has_none():
    assert key_for_pull("claude/foo", "Intro\n\nWork item: M01-0\n") == "M01-0"
    assert key_for_pull("claude/foo", "work item: m01-0  \r\nmore") == "M01-0"
    assert key_for_pull("m02-3-content-store", "Work item: M01-0") == "M02-3"  # branch wins
    assert key_for_pull("claude/foo", None) is None
    assert key_for_pull("claude/foo", "no key here") is None


def test_two_different_body_keys_are_ambiguous_but_the_same_key_twice_is_fine():
    assert key_for_pull("claude/foo", "Work item: M01-0\nWork item: M01-1") is None
    assert key_for_pull("claude/foo", "Work item: M01-0\nWork item: m01-0") == "M01-0"


def test_body_key_for_an_unknown_item_is_still_just_a_key():
    assert key_for_pull("claude/foo", "Work item: M99-9") == "M99-9"
    assert "M99-9" not in config.items  # the gate reports "no such work item"


def test_body_line_in_the_middle_of_a_sentence_does_not_count():
    assert key_for_pull("claude/foo", "This is the Work item: M01-0 for now") is None
    assert key_for_pull("claude/foo", "- Work item: M01-0") is None
    assert key_for_pull("claude/foo", "Work item: M01-0 and M01-1") is None


def test_open_pull_requests_resolve_their_key_from_the_body():
    from ghstate import pr_from_rest

    pull = {
        "number": 1, "state": "open", "draft": False, "body": "Work item: M01-0",
        "head": {"sha": "a" * 40, "ref": "claude/foo"}, "base": {"ref": "main"},
    }
    assert pr_from_rest(pull, [], [], []).key == "M01-0"
    pull["head"]["ref"] = "m02-3-x"
    assert pr_from_rest(pull, [], [], []).key == "M02-3"


def test_every_item_has_its_own_positive_issue():
    issues = [item.issue for item in config.items.values()]
    assert all(isinstance(i, int) and i > 0 for i in issues)
    assert len(set(issues)) == len(issues)


def test_load_rejects_a_missing_duplicate_or_invalid_issue(tmp_path):
    import shutil

    shutil.copytree(ROOT / "agents", tmp_path / "agents")
    path = tmp_path / "agents" / "work-items.toml"
    original = path.read_text()
    for bad, text in {
        "missing": original.replace("issue = 5\n", "", 1),
        "duplicate": original.replace("issue = 5\n", "issue = 4\n", 1),
        "zero": original.replace("issue = 5\n", "issue = 0\n", 1),
        "text": original.replace("issue = 5\n", 'issue = "5"\n', 1),
    }.items():
        path.write_text(text)
        with pytest.raises(ValueError):
            load(tmp_path)
        assert bad
    path.write_text(original)
    assert load(tmp_path).items["M01-1"].issue == 5


# Items of these milestones were all prepared before the scheduler's `prepare` step wrote work files
# just before an item starts (M02-13); later items get theirs from `prepare`.
PREPARED_UP_FRONT = ("M01", "M02", "M03")
# The design of a whole milestone, not the work file of one item (M13-1).
PLAN_FILES = ("M13-plan.md",)
HEADINGS = ["Scope", "Decisions implemented", "Lane and shared files", "Acceptance criteria", "Out of scope / follow-ups"]


def test_every_work_file_names_an_item_and_has_the_standard_headings():
    files = [p for p in (ROOT / "docs" / "work").glob("*.md") if p.name not in ("README.md", *PLAN_FILES)]
    assert files
    for path in files:
        assert path.stem in config.items, path.name
        found = re.findall(r"^## (.+)$", path.read_text(), re.M)
        assert found == HEADINGS, path.name


def test_every_item_prepared_up_front_has_a_work_file():
    for key, item in config.items.items():
        if item.milestone in PREPARED_UP_FRONT:
            assert (ROOT / "docs" / "work" / f"{key}.md").is_file(), key


def test_pr_body_is_populated_from_the_rest_payload():
    from ghstate import pr_from_rest

    pull = {
        "number": 4, "state": "open", "draft": False, "body": "Closes #20",
        "head": {"sha": "a" * 40, "ref": "m01-6-x"}, "base": {"ref": "main", "repo": {"full_name": "o/r"}},
    }
    got = pr_from_rest(pull, [], [], [])
    assert (got.body, got.repo) == ("Closes #20", "o/r")
    pull["body"] = None
    assert pr_from_rest(pull, [], [], []).body == ""


# M02-14: the items that add a Compose dependency for the M04-9 stand-ins hold compose.yaml while
# they run (from the M04-9 Architect review); dropping it from one must turn this test red.
# M08-10 adds the worker service and the Zoekt indexer (M08-5 prepare). M04-10's SMB part moved to
# M04-20 on 2026-12-22; M08-11 (secured OpenSearch stand-in) and M08-12 (Git mirror volume) join.
# M13-8 adds the console service and its volume; M13-13 corrects a comment there.
COMPOSE_USERS = ("M04-20", "M07-4", "M08-5", "M08-10", "M08-11", "M08-12", "M13-8", "M13-13")


def test_items_using_the_stand_ins_declare_compose_yaml():
    for key in COMPOSE_USERS:
        assert "compose.yaml" in config.items[key].shared, key
