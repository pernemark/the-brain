"""Hostile variants of the synthetic fixtures (M05-1 criteria 7 and 9): each must be unknown.

Each case takes a fresh ``raw_org()`` copy (with ``canary=True``, every string the mapping does
not read set to the canary first), changes one thing and returns the keyword arguments for
``repository_evidence``. Synthetic values only.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from tests.connectors.github.support import ORG_ID, canary_strings, from_raw, raw_org

from brain.connectors.github import Listing, TeamTree

Case = Callable[..., dict[str, Any]]


def _base(canary: bool) -> dict[str, Any]:
    """The fixtures, with every payload string the mapping does not read set to the canary."""
    return canary_strings(raw_org()) if canary else raw_org()


def deep_list(depth: int = 10_000) -> list[Any]:
    value: list[Any] = []
    for _ in range(depth):
        value = [value]
    return value


def _set(path: tuple[Any, ...], value: Any) -> Case:
    def case(canary: bool = False) -> dict[str, Any]:
        raw = _base(canary)
        holder: Any = raw
        for key in path[:-1]:
            holder = holder[key]
        holder[path[-1]] = value
        return from_raw(raw)

    return case


def _delete(path: tuple[Any, ...]) -> Case:
    def case(canary: bool = False) -> dict[str, Any]:
        raw = _base(canary)
        holder: Any = raw
        for key in path[:-1]:
            holder = holder[key]
        del holder[path[-1]]
        return from_raw(raw)

    return case


def _argument(name: str, value: Any) -> Case:
    def case(canary: bool = False) -> dict[str, Any]:
        return from_raw(_base(canary), **{name: value})

    return case


def _listing(name: str, make: Callable[[list[Any]], Any]) -> Case:
    def case(canary: bool = False) -> dict[str, Any]:
        raw = _base(canary)
        inputs = from_raw(raw)
        if name == "team_tree":
            inputs[name] = TeamTree(ORG_ID, make(raw[name]))
        else:
            inputs[name] = make(raw[name])
        return inputs

    return case


PATH = "1/../confluence:group/x"
HOSTILE: dict[str, Case] = {
    "repo-id-path": _set(("repository", "id"), PATH),
    "repo-id-comma": _set(("repository", "id"), "7,public"),
    "repo-id-public": _set(("repository", "id"), "public"),
    "repo-id-null": _set(("repository", "id"), None),
    "repo-id-deep": _set(("repository", "id"), deep_list()),
    "repo-id-huge": _set(("repository", "id"), 2**64),
    "repo-null": _set(("repository",), None),
    "repo-deep": _set(("repository",), deep_list()),
    "repo-class-dict": _set(("repository",), {"__class__": "dict"}),
    "repo-private-missing": _delete(("repository", "private")),
    "repo-private-str": _set(("repository", "private"), "false"),
    "repo-private-deep": _set(("repository", "private"), deep_list()),
    "repo-disabled-missing": _delete(("repository", "disabled")),
    "repo-disabled-str": _set(("repository", "disabled"), "true"),
    "repo-visibility-path": _set(("repository", "visibility"), PATH),
    "repo-visibility-public": _set(("repository", "visibility"), "public"),
    "repo-visibility-null": _set(("repository", "visibility"), None),
    "owner-missing": _delete(("repository", "owner")),
    "owner-null": _set(("repository", "owner"), None),
    "owner-class-dict": _set(("repository", "owner"), {"__class__": "dict"}),
    "owner-id-path": _set(("repository", "owner", "id"), PATH),
    "owner-id-missing": _delete(("repository", "owner", "id")),
    "owner-type-public": _set(("repository", "owner", "type"), "public"),
    "owner-type-missing": _delete(("repository", "owner", "type")),
    "collaborator-id-comma": _set(("collaborators", 0, "id"), "7,public"),
    "collaborator-id-public": _set(("collaborators", 0, "id"), "public"),
    "collaborator-id-class-dict": _set(("collaborators", 0, "id"), {"__class__": "dict"}),
    "collaborator-id-null": _set(("collaborators", 0, "id"), None),
    "collaborator-id-deep": _set(("collaborators", 0, "id"), deep_list()),
    "collaborator-id-negative": _set(("collaborators", 0, "id"), -7),
    "collaborator-id-missing": _delete(("collaborators", 0, "id")),
    "collaborator-type-organization": _set(("collaborators", 0, "type"), "Organization"),
    "collaborator-type-deep": _set(("collaborators", 0, "type"), deep_list()),
    "collaborator-type-missing": _delete(("collaborators", 0, "type")),
    "collaborator-permissions-class-dict": _set(
        ("collaborators", 0, "permissions"), {"__class__": "dict"}
    ),
    "collaborator-pull-public": _set(("collaborators", 0, "permissions", "pull"), "public"),
    "collaborator-entry-null": _set(("collaborators", 0), None),
    "collaborator-entry-deep": _set(("collaborators", 0), deep_list()),
    "collaborator-entry-public": _set(("collaborators", 0), "public"),
    "team-id-path": _set(("teams", 0, "id"), PATH),
    "team-id-public": _set(("teams", 0, "id"), "public"),
    "team-id-missing": _delete(("teams", 0, "id")),
    "team-permissions-null": _set(("teams", 0, "permissions"), None),
    "team-entry-public": _set(("teams", 0), "public"),
    "tree-id-deep": _set(("team_tree", 1, "id"), deep_list()),
    "tree-id-missing": _delete(("team_tree", 1, "id")),
    "tree-parent-public": _set(("team_tree", 1, "parent"), "public"),
    "tree-parent-id-comma": _set(("team_tree", 1, "parent", "id"), "7,public"),
    "tree-parent-missing": _delete(("team_tree", 1, "parent")),
    "tree-entry-null": _set(("team_tree", 1), None),
    "collaborators-incomplete": _listing("collaborators", lambda v: Listing(v, False)),
    "collaborators-entries-null": _listing("collaborators", lambda v: Listing(None, True)),
    "collaborators-entries-deep": _listing("collaborators", lambda v: Listing(deep_list(), True)),
    "teams-incomplete": _listing("teams", lambda v: Listing(v, "true")),
    "tree-incomplete": _listing("team_tree", lambda v: Listing(v, 1)),
    "host-path": _argument("host", "github.com/../confluence:group"),
    "host-public": _argument("host", "public"),
    "host-comma": _argument("host", "github.com,public"),
    "host-deep": _argument("host", deep_list()),
    "repository-id-argument-str": _argument("repository_id", "1001"),
    "anonymous-public-str": _argument("anonymous_public", "public"),
    "collaborators-null": _argument("collaborators", None),
    "teams-null": _argument("teams", None),
    "tree-null": _argument("team_tree", None),
    "read-at-naive": _argument("read_at", datetime(2026, 6, 1, 12, 0)),
    "read-at-future": _argument("read_at", datetime(9000, 1, 1, tzinfo=UTC)),
    "read-at-str": _argument("read_at", "2026-06-01T12:00:00Z"),
}
