"""M05-1 criterion 5: collaborators. Synthetic payloads only."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import MESSAGES
from brain.connectors.github.unknown_policy import ACCESS, ACCOUNT_TYPE
from brain.core.connector_api import PermissionUnknown
from tests.connectors.github.support import (
    FIXTURE_USERS,
    collaborator,
    evaluate,
    listing,
    load,
    org_inputs,
    principals,
    user,
    user_inputs,
)

BUILTIN = ["read", "triage", "write", "maintain", "admin", "pull", "push"]


def only_collaborators(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The organisation repository with these collaborators and no team."""
    return org_inputs() | {
        "collaborators": listing(entries),
        "teams": listing([]),
        "team_tree": None,
    }


def unknown(inputs: dict[str, Any]) -> str:
    with pytest.raises(PermissionUnknown) as raised:
        evaluate(inputs)
    assert type(raised.value) is PermissionUnknown
    assert str(raised.value) in MESSAGES
    return str(raised.value)


@pytest.mark.parametrize("role", BUILTIN)
def test_users_with_read(role: str) -> None:
    entries = [
        collaborator(7, role=role, pull=None),
        collaborator(8, role=role, pull=True),
        collaborator(9, role=None, pull=True),
    ]
    assert principals(evaluate(only_collaborators(entries))) == {user(7), user(8), user(9)}


def test_bot_grants_nothing() -> None:
    entries = [collaborator(40, role="admin", kind="Bot"), collaborator(7)]
    assert principals(evaluate(only_collaborators(entries))) == {user(7)}
    bot_only = [collaborator(40, role="admin", kind="Bot")]
    assert principals(evaluate(only_collaborators(bot_only))) == set()
    # A bot entry is still validated.
    unknown(only_collaborators([{"id": 40, "type": "Bot"}]))


def test_owner_of_user_repository() -> None:
    assert principals(evaluate(user_inputs())) == {user(7), user(9)}
    assert principals(evaluate(user_inputs() | {"collaborators": listing([])})) == {user(9)}
    # The owner is added even when the listing does not hold the owner.
    empty_teams = user_inputs() | {"teams": listing([])}
    assert principals(evaluate(empty_teams)) == {user(7), user(9)}


@pytest.mark.parametrize("kind", ["Organization", "Mannequin", "user", "USER", "bot", "", "Team"])
def test_unknown_account_types(kind: str) -> None:
    entries = [collaborator(7), collaborator(8, kind=kind)]
    assert unknown(only_collaborators(entries)) == ACCOUNT_TYPE


@pytest.mark.parametrize(
    "role", ["synthetic-custom-role", "Admin", "READ", "Write", "read ", "", "none", "owner"]
)
def test_unknown_roles(role: str) -> None:
    entries = [collaborator(7), collaborator(8, role=role, pull=None)]
    assert unknown(only_collaborators(entries)) == ACCESS


@pytest.mark.parametrize("role", BUILTIN)
def test_role_and_pull_disagree(role: str) -> None:
    entries = [collaborator(7), collaborator(8, role=role, pull=False)]
    assert unknown(only_collaborators(entries)) == ACCESS


def test_custom_role_decided_by_pull() -> None:
    entries = [
        collaborator(7, role="synthetic-custom-role", pull=True),
        collaborator(8, role="Admin", pull=True),
        collaborator(9, role="synthetic-custom-role", pull=False),
    ]
    assert principals(evaluate(only_collaborators(entries))) == {user(7), user(8)}


def test_pull_false_grants_nothing() -> None:
    entries = [collaborator(7), collaborator(8, role=None, pull=False)]
    assert principals(evaluate(only_collaborators(entries))) == {user(7)}


@pytest.mark.parametrize(
    "permissions",
    [{}, {"pull": 1}, {"pull": "true"}, {"pull": None}, {"admin": True}, None, [], "read"],
)
def test_permissions_without_bool_pull(permissions: Any) -> None:
    entry = collaborator(8, role="read")
    entry["permissions"] = permissions
    unknown(only_collaborators([collaborator(7), entry]))


def test_neither_role_nor_permissions() -> None:
    unknown(only_collaborators([collaborator(7), collaborator(8, role=None, pull=None)]))


def test_outside_collaborator_from_fixture() -> None:
    entries = load("collaborators_affiliation_all.json")
    assert len(entries) == 6
    expected = {user(i) for i in FIXTURE_USERS}
    assert len(expected) == 5
    assert principals(evaluate(only_collaborators(entries))) == expected
