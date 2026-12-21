"""Shared helpers for the GitHub permission mapping tests. Synthetic fixtures only, no network."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from brain.connectors.github import Listing, TeamTree, repository_evidence
from brain.core.connector_api import PermissionEvidence

FIXTURES = Path(__file__).parent / "fixtures"
HOST = "github.com"
OTHER_HOST = "code.example.test"
ORG_ID = 500
ORG_REPO_ID = 1001
USER_REPO_ID = 1002
FORK_REPO_ID = 1003
READ_AT = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
CANARY = "LEAK-CANARY-GH"

# What the fixtures grant to a private organisation-owned repository.
FIXTURE_USERS = frozenset({7, 8, 9, 30, 31})
FIXTURE_TEAMS = frozenset({10, 11, 12, 13})


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def user(user_id: int, host: str = HOST) -> str:
    return f"github:user/{host}/{user_id}"


def team(team_id: int, host: str = HOST) -> str:
    return f"github:team/{host}/{team_id}"


def org_repository(visibility: str = "private") -> dict[str, Any]:
    record: dict[str, Any] = load("repository_org_private.json")
    record["visibility"] = visibility
    record["private"] = visibility != "public"
    return record


def collaborator(
    user_id: int, role: str | None = "read", pull: bool | None = True, kind: str = "User"
) -> dict[str, Any]:
    entry: dict[str, Any] = {"login": f"synthetic-user-{user_id}", "id": user_id, "type": kind}
    if role is not None:
        entry["role_name"] = role
    if pull is not None:
        entry["permissions"] = {"pull": pull, "push": False, "admin": False}
    return entry


def repo_team(team_id: int, role: str | None = "pull", pull: bool | None = True) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": team_id, "slug": f"synthetic-team-{team_id}"}
    if role is not None:
        entry["permission"] = role
    if pull is not None:
        entry["permissions"] = {"pull": pull, "push": False, "admin": False}
    return entry


def tree_entry(team_id: int, parent: int | None) -> dict[str, Any]:
    return {
        "id": team_id,
        "slug": f"synthetic-team-{team_id}",
        "parent": None if parent is None else {"id": parent, "slug": f"synthetic-team-{parent}"},
    }


def listing(entries: Any, complete: Any = True) -> Listing:
    return Listing(entries, complete)


def tree(entries: Any, org_id: Any = ORG_ID) -> TeamTree:
    return TeamTree(org_id, Listing(entries, True))


def org_inputs(visibility: str = "private") -> dict[str, Any]:
    """Valid keyword arguments for the organisation-owned fixture repository."""
    return {
        "host": HOST,
        "anonymous_public": True,
        "repository_id": ORG_REPO_ID,
        "repository": org_repository(visibility),
        "collaborators": listing(load("collaborators_affiliation_all.json")),
        "teams": listing(load("teams.json")),
        "team_tree": tree(load("org_teams.json")),
        "read_at": READ_AT,
    }


def user_inputs() -> dict[str, Any]:
    """Valid keyword arguments for the user-owned fixture repository (owner 9)."""
    return {
        "host": HOST,
        "anonymous_public": True,
        "repository_id": USER_REPO_ID,
        "repository": load("repository_user_private.json"),
        "collaborators": listing([collaborator(7)]),
        "teams": None,
        "team_tree": None,
        "read_at": READ_AT,
    }


def evaluate(inputs: dict[str, Any]) -> PermissionEvidence:
    return repository_evidence(**copy.copy(inputs))


def principals(evidence: PermissionEvidence) -> set[str]:
    return set(evidence.principal_strings())


def fixture_grants(host: str = HOST) -> set[str]:
    return {user(i, host) for i in FIXTURE_USERS} | {team(i, host) for i in FIXTURE_TEAMS}


# The only strings the mapping reads whose value decides the answer (role names beside a
# `permissions` object are decided by `pull`, so they may be the canary too).
READ_STRINGS = frozenset({"type", "visibility"})


def canary_strings(value: Any, keep: frozenset[str] = READ_STRINGS) -> Any:
    """``value`` with every string replaced by the canary, but those under the keys ``keep``."""
    if isinstance(value, dict):
        return {
            key: item if key in keep and isinstance(item, str) else canary_strings(item, keep)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [canary_strings(item, keep) for item in value]
    if isinstance(value, str):
        return CANARY
    return value


def raw_org(visibility: str = "private") -> dict[str, Any]:
    """The organisation-owned fixtures as plain JSON values (no ``Listing`` around them)."""
    return {
        "repository": org_repository(visibility),
        "collaborators": load("collaborators_affiliation_all.json"),
        "teams": load("teams.json"),
        "team_tree": load("org_teams.json"),
    }


def from_raw(raw: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """Keyword arguments for :func:`repository_evidence` from :func:`raw_org` values."""
    inputs: dict[str, Any] = {
        "host": HOST,
        "anonymous_public": True,
        "repository_id": ORG_REPO_ID,
        "repository": raw["repository"],
        "collaborators": None if raw["collaborators"] is None else listing(raw["collaborators"]),
        "teams": None if raw["teams"] is None else listing(raw["teams"]),
        "team_tree": None if raw["team_tree"] is None else tree(raw["team_tree"]),
        "read_at": READ_AT,
    }
    inputs.update(overrides)
    return inputs
