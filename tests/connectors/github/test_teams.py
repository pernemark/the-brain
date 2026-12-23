"""M05-1 criterion 6: repository teams and the organisation's team tree. Synthetic only."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from brain.connectors.github import MESSAGES
from brain.connectors.github.unknown_policy import ACCESS, TREE, USER_TEAMS
from brain.core.connector_api import PermissionEvidence, PermissionUnknown
from tests.connectors.github.support import (
    evaluate,
    listing,
    org_inputs,
    principals,
    repo_team,
    team,
    tree,
    tree_entry,
    user_inputs,
)

# Four levels under team 10, with siblings at every level and a parent above it:
# 1 > {10, 15}; 10 > {11, 14}; 11 > {12, 17}; 12 > 13; 15 > 16; 20 > 21.
DEEP_TREE = [
    tree_entry(1, None),
    tree_entry(10, 1),
    tree_entry(15, 1),
    tree_entry(11, 10),
    tree_entry(14, 10),
    tree_entry(12, 11),
    tree_entry(17, 11),
    tree_entry(13, 12),
    tree_entry(16, 15),
    tree_entry(20, None),
    tree_entry(21, 20),
]
GUARD_SECONDS = 10.0


def with_teams(teams: list[dict[str, Any]], entries: Any = DEEP_TREE) -> dict[str, Any]:
    """The organisation repository with no collaborator and these teams."""
    return org_inputs() | {
        "collaborators": listing([]),
        "teams": listing(teams),
        "team_tree": None if entries is None else tree(entries),
    }


def unknown(inputs: dict[str, Any]) -> str:
    """Raise-or-fail with a guard: a mutant that loops forever fails here instead of hanging."""
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            outcome["result"] = evaluate(inputs)
        except Exception as error:  # recorded for the assertion below
            outcome["error"] = error

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(GUARD_SECONDS)
    assert not worker.is_alive(), "the mapping did not finish within the guard"
    error = outcome.get("error")
    assert type(error) is PermissionUnknown, outcome
    assert str(error) in MESSAGES
    return str(error)


def teams_of(evidence: PermissionEvidence) -> set[str]:
    return {value for value in principals(evidence) if value.startswith("github:team/")}


def test_team_with_read() -> None:
    for role in ["read", "triage", "write", "maintain", "admin", "pull", "push"]:
        granted = principals(evaluate(with_teams([repo_team(16, role=role, pull=None)])))
        assert granted == {team(16)}
    granted = principals(evaluate(with_teams([repo_team(16, role="synthetic-custom", pull=True)])))
    assert granted == {team(16)}


def test_descendants_inherit() -> None:
    granted = teams_of(evaluate(with_teams([repo_team(10)])))
    assert granted == {team(i) for i in (10, 11, 12, 13, 14, 17)}
    assert team(1) not in granted  # the parent
    assert team(15) not in granted  # a sibling
    assert team(16) not in granted  # a sibling's child
    granted = teams_of(evaluate(with_teams([repo_team(11)])))
    assert granted == {team(i) for i in (11, 12, 13, 17)}
    assert teams_of(evaluate(with_teams([repo_team(13)]))) == {team(13)}
    assert teams_of(evaluate(with_teams([repo_team(12), repo_team(20)]))) == {
        team(i) for i in (12, 13, 20, 21)
    }


def test_team_without_read_adds_no_descendants() -> None:
    teams = [repo_team(10, role=None, pull=False), repo_team(12)]
    assert teams_of(evaluate(with_teams(teams))) == {team(12), team(13)}
    assert teams_of(evaluate(with_teams([repo_team(1, role="custom", pull=False)]))) == set()


def test_team_missing_from_tree() -> None:
    assert unknown(with_teams([repo_team(99)])) == TREE
    # A team without read missing from the tree is unknown too: the tree is inconsistent.
    assert unknown(with_teams([repo_team(10), repo_team(99, role=None, pull=False)])) == TREE


def test_dangling_parent() -> None:
    assert unknown(with_teams([repo_team(10)], [*DEEP_TREE, tree_entry(30, 31)])) == TREE
    assert unknown(with_teams([repo_team(20)], [tree_entry(20, None), tree_entry(10, 1)])) == TREE


def test_cycle() -> None:
    self_parent = [tree_entry(10, 10)]
    assert unknown(with_teams([repo_team(10)], self_parent)) == TREE
    three = [tree_entry(10, 12), tree_entry(11, 10), tree_entry(12, 11)]
    assert unknown(with_teams([repo_team(10)], three)) == TREE
    # A cycle elsewhere in the tree, beside a valid subtree, is unknown as well.
    beside = [*DEEP_TREE, tree_entry(30, 31), tree_entry(31, 30)]
    assert unknown(with_teams([repo_team(13)], beside)) == TREE
    below = [*DEEP_TREE, tree_entry(40, 41), tree_entry(41, 40), tree_entry(42, 41)]
    assert unknown(with_teams([repo_team(13)], below)) == TREE


def test_duplicate_tree_entries() -> None:
    same = [*DEEP_TREE, tree_entry(11, 10)]
    assert teams_of(evaluate(with_teams([repo_team(11)], same))) == {
        team(i) for i in (11, 12, 13, 17)
    }
    moved = [*DEEP_TREE, tree_entry(11, 15)]
    assert unknown(with_teams([repo_team(11)], moved)) == TREE
    rooted = [*DEEP_TREE, tree_entry(11, None)]
    assert unknown(with_teams([repo_team(11)], rooted)) == TREE


def test_teams_on_user_repository() -> None:
    assert unknown(user_inputs() | {"teams": listing([repo_team(10)])}) == USER_TEAMS
    unowned = user_inputs() | {"teams": listing([repo_team(10, role=None, pull=False)])}
    assert unknown(unowned) == USER_TEAMS
    assert unknown(user_inputs() | {"team_tree": tree(DEEP_TREE, 9)}) == USER_TEAMS


def test_tree_needed_only_when_a_team_grants() -> None:
    no_read = [repo_team(10, role=None, pull=False)]
    assert principals(evaluate(with_teams(no_read, None))) == set()
    assert principals(evaluate(with_teams([], None))) == set()
    assert unknown(with_teams([repo_team(10)], None)) == TREE


@pytest.mark.parametrize("role", ["Admin", "PULL", "synthetic-custom", ""])
def test_team_role_outside_builtin(role: str) -> None:
    assert unknown(with_teams([repo_team(10, role=role, pull=None)])) == ACCESS


def test_team_role_and_pull_disagree() -> None:
    assert unknown(with_teams([repo_team(10, role="push", pull=False)])) == ACCESS


def test_deep_chain_is_iterative() -> None:
    depth = 5_000
    chain = [tree_entry(1, None)] + [tree_entry(i, i - 1) for i in range(2, depth + 1)]
    granted = teams_of(evaluate(with_teams([repo_team(1)], chain)))
    assert len(granted) == depth
    cyclic = [tree_entry(i, i - 1) for i in range(2, depth + 1)] + [tree_entry(1, depth)]
    assert unknown(with_teams([repo_team(1)], cyclic)) == TREE
