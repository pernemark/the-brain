"""Sequences of reads: deactivation, renames, revocation and inheritance (M06-1 criterion 11).

Synthetic: invented users, groups and pages on ``wiki.example.org``. Each test maps several inputs
in turn, for a page and for an attachment and a comment of it; the mapping holds no state between
calls, so each read sees only its own input.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from brain.connectors.confluence import (
    NO_RESTRICTION,
    AccessInput,
    Grants,
    Node,
    NoRestriction,
    map_access,
)
from tests.connectors.confluence.builders import (
    access,
    at,
    grants,
    group_id,
    node,
    space,
    state,
    user,
    user_id,
)

Restriction = Grants | NoRestriction
Read = Callable[..., AccessInput]
KINDS = ["page", "attachment", "comment"]


def names(value: AccessInput) -> set[str]:
    return set(map_access(value).evidence.principal_strings())


def reader(kind: str) -> Read:
    """A read of the item of ``kind`` whose page holds ``restriction`` (the page's own for a page,
    the container's for an attachment or comment) under ``ancestors``."""

    def read(
        restriction: Restriction = NO_RESTRICTION,
        ancestors: tuple[Node, ...] = (),
        **kwargs: object,
    ) -> AccessInput:
        if kind == "page":
            return access(node("page-1", restriction), ancestors=ancestors, **kwargs)  # type: ignore[arg-type]
        return access(
            node("x-1", kind=kind),
            container=node("page-1", restriction),
            ancestors=ancestors,
            **kwargs,  # type: ignore[arg-type]
        )

    return read


@pytest.mark.parametrize("kind", KINDS)
def test_deactivated_user_drops(kind: str) -> None:
    read = reader(kind)
    granted = space(grants(["alice", "bob"]))
    first = read(
        grants([user("alice", None)]),
        space_value=granted,
        user_states=[state("alice", True, at(1))],
    )
    second = read(
        grants([user("alice", None)]),
        space_value=granted,
        user_states=[state("alice", False, at(2))],
    )
    assert names(first) == {user_id("alice")}
    assert names(second) == set()


@pytest.mark.parametrize("kind", KINDS)
def test_username_change_keeps_the_principal(kind: str) -> None:
    # The input holds only the userKey, never the username: a rename keeps the key, so the read
    # before and the read after the rename are the same input and give the same principal.
    read = reader(kind)
    before = read(grants(["8a7f-0001"]), space_value=space(grants(["8a7f-0001"])))
    after = read(grants(["8a7f-0001"]), space_value=space(grants(["8a7f-0001"])))
    assert names(before) == names(after) == {user_id("8a7f-0001")}


@pytest.mark.parametrize("kind", KINDS)
def test_group_rename_gives_the_new_principal(kind: str) -> None:
    read = reader(kind)
    before = read(grants(groups=["writers"]), space_value=space(grants(groups=["writers"])))
    after = read(grants(groups=["authors"]), space_value=space(grants(groups=["authors"])))
    assert names(before) == {group_id("writers")}
    assert names(after) == {group_id("authors")}


@pytest.mark.parametrize("kind", KINDS)
def test_revocation_drops(kind: str) -> None:
    read = reader(kind)

    def state_of(space_groups: list[str], groups: list[str], users: list[str]) -> set[str]:
        return names(
            read(grants(users, groups), space_value=space(grants(["alice", "bob"], space_groups)))
        )

    everyone = {group_id("dev"), group_id("ops"), user_id("alice"), user_id("bob")}
    assert state_of(["dev", "ops"], ["dev", "ops"], ["alice", "bob"]) == everyone
    assert state_of(["ops"], ["dev", "ops"], ["alice", "bob"]) == everyone - {group_id("dev")}
    assert state_of(["dev", "ops"], ["ops"], ["alice", "bob"]) == everyone - {group_id("dev")}
    assert state_of(["dev", "ops"], ["dev", "ops"], ["alice"]) == everyone - {user_id("bob")}


@pytest.mark.parametrize("kind", KINDS)
def test_inheritance_changes(kind: str) -> None:
    read = reader(kind)
    granted = space(grants(["alice"], ["dev", "ops"]))
    everyone = {group_id("dev"), group_id("ops"), user_id("alice")}
    open_tree = (node("root"), node("parent"))
    # An ancestor gains a restriction: every descendant narrows.
    assert names(read(ancestors=open_tree, space_value=granted)) == everyone
    gained = (node("root"), node("parent", grants(groups=["dev"])))
    assert names(read(ancestors=gained, space_value=granted)) == {group_id("dev")}
    # It loses it, while the root keeps one: widens only to what the remaining levels allow.
    partly = (node("root", grants(groups=["dev", "ops"])), node("parent"))
    assert names(read(ancestors=partly, space_value=granted)) == {group_id("dev"), group_id("ops")}


@pytest.mark.parametrize("kind", KINDS)
def test_moves_under_and_out_of_a_restricted_parent(kind: str) -> None:
    read = reader(kind)
    granted = space(grants(["alice"], ["dev", "ops"]))
    everyone = {group_id("dev"), group_id("ops"), user_id("alice")}
    assert names(read(ancestors=(node("open"),), space_value=granted)) == everyone
    moved_in = (node("secret", grants(["alice"])),)
    assert names(read(ancestors=moved_in, space_value=granted)) == {user_id("alice")}
    assert names(read(ancestors=(node("open"),), space_value=granted)) == everyone


@pytest.mark.parametrize("kind", ["attachment", "comment"])
def test_attachments_and_comments_follow_their_container(kind: str) -> None:
    granted = space(grants(groups=["dev", "ops"]))
    restricted = grants(groups=["dev"])
    open_container = access(node("x-1", kind=kind), container=node("page-1"), space_value=granted)
    closed = access(
        node("x-1", kind=kind), container=node("page-1", restricted), space_value=granted
    )
    own = access(
        node("x-1", grants(groups=["ops"]), kind=kind),
        container=node("page-1", restricted),
        space_value=granted,
    )
    assert names(open_container) == {group_id("dev"), group_id("ops")}
    assert names(closed) == {group_id("dev")}
    assert names(own) == set()
    trashed = access(
        node("x-1", kind=kind), container=node("page-1", status="trashed"), space_value=granted
    )
    with pytest.raises(Exception, match="trashed, deleted or a draft"):
        map_access(trashed)
