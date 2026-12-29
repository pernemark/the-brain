"""The organisation's team tree and the descendants of a team (``docs/work/M05-1.md`` decision 8).

Child teams inherit a parent team's access, so a team granting read also grants every descendant,
to any depth. The tree is read from the organisation's complete team listing (``id`` and
``parent`` of each team); the repository team listing's own ``parent`` fields are never used.
Unknown: a tree of another organisation than the repository's owner, an entry without ``id`` or
``parent``, one team listed twice with different parents, a parent missing from the tree, and a
cycle (a team that cannot be reached from a root, a self-parent included). The walk is iterative
and bounded by the tree's size: no recursion.

**What a team inherits is read twice** (``docs/work/M05-24.md`` decision 7): the repository's teams
and the tree are two listings, so a team can lose the repository while another is put below it in
between. Where a repository team that reads :func:`inherits`, the tree and then the repository's
teams are listed again, and only what both readings say counts (:func:`in_both`).
"""

from __future__ import annotations

from collections.abc import Iterable

from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.access_policy import team_answers
from brain.connectors.github.principal_ids_policy import valid_id
from brain.connectors.github.records_policy import (
    Listing,
    TeamTree,
    as_object,
    entries_of,
    required,
    required_id,
)
from brain.core.connector_api import PermissionUnknown


def _parent(entry: dict[str, object]) -> int | None:
    parent = required(entry, "parent", fail.TREE)
    if parent is None:
        return None
    return required_id(as_object(parent, fail.TREE), "id", fail.TREE)


def read_tree(tree: object, owner_id: int) -> dict[int, tuple[int, ...]]:
    """Each team's children, from a consistent, acyclic tree of the organisation ``owner_id``."""
    if type(tree) is not TeamTree or not valid_id(tree.org_id):
        raise fail.unknown(fail.TREE)
    if tree.org_id != owner_id:
        raise fail.unknown(fail.OTHER_ORG)
    parents: dict[int, int | None] = {}
    for value in entries_of(tree.listing):
        entry = as_object(value, fail.TREE)
        team_id = required_id(entry, "id", fail.TREE)
        parent = _parent(entry)
        if team_id in parents and parents[team_id] != parent:
            raise fail.unknown(fail.TREE)
        parents[team_id] = parent
    children: dict[int, list[int]] = {team_id: [] for team_id in parents}
    roots: list[int] = []
    for team_id, parent in parents.items():
        if parent is None:
            roots.append(team_id)
        elif parent in children:
            children[parent].append(team_id)
        else:
            raise fail.unknown(fail.TREE)  # a parent missing from the tree
    if len(_reachable(roots, children)) != len(parents):
        raise fail.unknown(fail.TREE)  # a team in (or below) a cycle has no root above it
    return {team_id: tuple(kids) for team_id, kids in children.items()}


def _reachable(starts: Iterable[int], children: dict[int, list[int]]) -> set[int]:
    seen: set[int] = set()
    pending = list(starts)
    while pending:
        team_id = pending.pop()
        if team_id in seen:
            continue
        seen.add(team_id)
        pending.extend(children[team_id])
    return seen


def inherits(teams: Listing, tree: TeamTree, owner_id: int) -> bool:
    """A repository team with read has a team below it. False for listings that cannot be read:
    the evidence made from them is unknown."""
    try:
        children = read_tree(tree, owner_id)
        return any(children.get(team) for team, read in team_answers(teams).items() if read)
    except PermissionUnknown:
        return False


def in_both(
    first: dict[int, tuple[int, ...]], second: dict[int, tuple[int, ...]]
) -> dict[int, tuple[int, ...]]:
    """The teams of ``first``, each with those children that ``second`` gives it too."""
    return {
        team: tuple(kid for kid in kids if kid in second.get(team, ()))
        for team, kids in first.items()
    }


def with_descendants(teams: Iterable[int], children: dict[int, tuple[int, ...]]) -> set[int]:
    """``teams`` and every descendant of each; unknown when a team is not in the tree."""
    seen: set[int] = set()
    pending = list(teams)
    while pending:
        team_id = pending.pop()
        if team_id not in children:
            raise fail.unknown(fail.TREE)
        if team_id in seen:
            continue
        seen.add(team_id)
        pending.extend(children[team_id])
    return seen
