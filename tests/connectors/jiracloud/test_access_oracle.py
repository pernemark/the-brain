"""Oracle tests of the Jira Cloud mapping: soundness, exactness, narrowing (M06-11 criterion 8).

Synthetic: seeded made-up sites (:mod:`.oracle_world`), told to the mapping through the documented
payload shapes (:mod:`.oracle_told`). The holders of an emitted principal are what the identity
mapping gives it (decision 9): a user principal its account, a group or application principal its
accounts that can sign in (active, no customer), ``authenticated`` every such account.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from brain.connectors.jiracloud import AccessResult, map_access
from brain.core.connector_api import PUBLIC, PermissionUnknown, Principal, check_namespaces
from tests.connectors.jiracloud.builders import INSTANCE, decode
from tests.connectors.jiracloud.oracle_told import to_request
from tests.connectors.jiracloud.oracle_world import (
    Pair,
    Universe,
    account_id,
    build,
    holder,
    readers,
    with_access,
)


def held_by(u: Universe, principal: Principal) -> set[int]:
    assert principal.value != PUBLIC
    assert principal.value.startswith(f"jiracloud:{principal.kind}/{INSTANCE}")
    if principal.kind == "authenticated":
        return with_access(u)
    ident = decode(principal.value.split("/", 2)[2])
    if principal.kind == "app":
        return {i for i in with_access(u) if u.has_app[i]}
    if principal.kind == "group":
        return u.members[ident] & with_access(u)
    assert principal.kind == "user"
    (index,) = [i for i in range(u.users) if account_id(i) == ident]
    return {index}


def holders_of(u: Universe, result: AccessResult) -> set[int]:
    return set().union(*(held_by(u, p) for p in result.evidence.principals))


def outcome(u: Universe) -> AccessResult | None:
    """The mapping's result, or None when it raises (a listing not read)."""
    try:
        return map_access(to_request(u))
    except PermissionUnknown:
        level_cut = u.security is not None and not u.level_complete
        assert level_cut or (not u.browse_complete and set(u.browse) <= set(u.hidden))
        return None


def persons(u: Universe, found: set[int]) -> set[int]:
    return {i for i in found if u.kinds[i] == "atlassian"}


def test_sound() -> None:
    raised = named = 0
    for seed in range(3000):
        u = build(seed, False)
        result = outcome(u)
        if result is None:
            raised += 1
            continue
        assert holders_of(u, result) <= readers(u), seed
        named += bool(result.evidence.principals)
        if result.exact:  # an exact result leaves out no person who may read
            assert persons(u, readers(u)) <= holders_of(u, result), seed
        check_namespaces(result.evidence, frozenset({"jiracloud"}))
        for principal in result.evidence.principals:
            assert principal.kind in ("user", "group", "app", "authenticated")
            if principal.kind == "user":
                (index,) = held_by(u, principal)
                assert u.active[index], seed
                assert u.kinds[index] == "atlassian", seed
    assert raised < 300
    assert named > 700  # the universes are not all empty


def test_exact_when_fully_known() -> None:
    named = 0
    for seed in range(100_000, 103_000):
        u = build(seed, True)
        result = map_access(to_request(u))
        assert result.exact, (seed, result.reasons)
        held = holders_of(u, result)
        assert persons(u, readers(u)) <= held <= readers(u), seed
        named += bool(held)
    assert named > 1000


def _remove_browse(u: Universe) -> Universe | None:
    return replace(u, browse=u.browse[1:]) if len(u.browse) > 1 else None


def _remove_level(u: Universe) -> Universe | None:
    return replace(u, security=u.security[1:]) if u.security else None


def _add_level(u: Universe) -> Universe | None:
    if u.kind == "project" or u.security is not None:
        return None
    added: list[Pair] = [holder(u)]
    return replace(u, security=added)


def _add_visibility(u: Universe) -> Universe | None:
    if u.kind != "comment" or u.visibility is not None:
        return None
    return replace(u, visibility=("group", sorted(u.members)[0]))


def _no_membership(u: Universe) -> Universe | None:
    listed = sorted(u.listed_groups.items())
    return replace(u, listed_groups=dict(listed[1:])) if listed else None


def _no_role(u: Universe) -> Universe | None:
    return replace(u, listed_roles=set(sorted(u.listed_roles)[1:])) if u.listed_roles else None


def _no_states(u: Universe) -> Universe | None:
    return replace(u, told_states=dict.fromkeys(u.told_states, "none"))


CHANGES: tuple[Callable[[Universe], Universe | None], ...] = (
    _remove_browse,
    _remove_level,
    _add_level,
    _add_visibility,
    _no_membership,
    _no_role,
    _no_states,
)


def test_changes_only_narrow() -> None:
    checked = 0
    for seed in range(200_000, 201_000):
        u = build(seed, seed % 2 == 0)
        before = outcome(u)
        if before is None:
            continue
        held = holders_of(u, before)
        for change in CHANGES:
            changed = change(u)
            after = None if changed is None else outcome(changed)
            if changed is None or after is None:
                continue  # raising is narrower than any evidence
            assert holders_of(changed, after) <= held, (seed, change.__name__)
            checked += 1
    assert checked > 3000
