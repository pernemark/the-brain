"""M05-1 criterion 4: visibility, disabled, archived and forked repositories. Synthetic only."""

from __future__ import annotations

from typing import Any

import pytest
from tests.connectors.github.support import (
    FORK_REPO_ID,
    HOST,
    ORG_ID,
    evaluate,
    fixture_grants,
    from_raw,
    load,
    org_inputs,
    principals,
    raw_org,
    user_inputs,
)

from brain.connectors.github import MESSAGES, Listing
from brain.core.connector_api import PUBLIC, PermissionUnknown

UNKNOWN_LISTINGS: dict[str, Any] = {
    "collaborators": Listing([{"id": "x"}], False),
    "teams": Listing(iter([]), True),
    "team_tree": "not a tree",
}


def unknown(inputs: dict[str, Any]) -> None:
    with pytest.raises(PermissionUnknown) as raised:
        evaluate(inputs)
    assert type(raised.value) is PermissionUnknown
    assert str(raised.value) in MESSAGES


def test_public_anonymous() -> None:
    assert principals(evaluate(org_inputs("public"))) == {PUBLIC}


def test_public_instance_only() -> None:
    inputs = org_inputs("public") | {"anonymous_public": False}
    assert principals(evaluate(inputs)) == {f"github:instance-users/{HOST}"}


@pytest.mark.parametrize("anonymous", [True, False])
def test_public_ignores_listings(anonymous: bool) -> None:
    expected = principals(evaluate(org_inputs("public") | {"anonymous_public": anonymous}))
    none = org_inputs("public") | {
        "anonymous_public": anonymous,
        "collaborators": None,
        "teams": None,
        "team_tree": None,
    }
    assert principals(evaluate(none)) == expected
    hostile = org_inputs("public") | {"anonymous_public": anonymous} | UNKNOWN_LISTINGS
    assert principals(evaluate(hostile)) == expected


def test_private_grants_only() -> None:
    assert principals(evaluate(org_inputs("private"))) == fixture_grants()


def test_internal_adds_org_members() -> None:
    expected = fixture_grants() | {f"github:org-members/{HOST}/{ORG_ID}"}
    assert principals(evaluate(org_inputs("internal"))) == expected


@pytest.mark.parametrize("visibility", ["public", "private", "internal"])
@pytest.mark.parametrize("anonymous", [True, False])
def test_disabled_is_nobody(visibility: str, anonymous: bool) -> None:
    inputs: dict[str, Any] = org_inputs(visibility) | {"anonymous_public": anonymous}
    inputs["repository"]["disabled"] = True
    assert principals(evaluate(inputs)) == set()
    inputs |= {"collaborators": None, "teams": None, "team_tree": None}
    assert principals(evaluate(inputs)) == set()
    inputs |= UNKNOWN_LISTINGS
    assert principals(evaluate(inputs)) == set()


@pytest.mark.parametrize(
    ("visibility", "private"),
    [("public", True), ("private", False), ("internal", False)],
)
def test_visibility_disagreement(visibility: str, private: bool) -> None:
    inputs = org_inputs(visibility)
    inputs["repository"]["private"] = private
    unknown(inputs)


@pytest.mark.parametrize(
    "visibility",
    [
        "Public",
        "PRIVATE",
        "Internal",
        "secret",
        "",
        " public",
        "public ",
        None,
        0,
        True,
        ["public"],
    ],
)
def test_visibility_case_and_unknown_values(visibility: Any) -> None:
    for private in (True, False):
        inputs = org_inputs()
        inputs["repository"]["visibility"] = visibility
        inputs["repository"]["private"] = private
        unknown(inputs)


@pytest.mark.parametrize("private", [True, False])
def test_missing_visibility_decided_by_private(private: bool) -> None:
    inputs = org_inputs()
    del inputs["repository"]["visibility"]
    inputs["repository"]["private"] = private
    expected = fixture_grants() if private else {PUBLIC}
    assert principals(evaluate(inputs)) == expected


def test_internal_user_owned() -> None:
    inputs = user_inputs()
    inputs["repository"]["visibility"] = "internal"
    unknown(inputs)


@pytest.mark.parametrize("anonymous", [1, 0, "true", None, "yes"])
def test_anonymous_public_exactly_bool(anonymous: Any) -> None:
    unknown(org_inputs("public") | {"anonymous_public": anonymous})
    unknown(org_inputs("private") | {"anonymous_public": anonymous})


@pytest.mark.parametrize(
    ("visibility", "missing"),
    [
        ("private", "collaborators"),
        ("internal", "collaborators"),
        ("private", "teams"),
        ("internal", "teams"),
        ("private", "team_tree"),
        ("internal", "team_tree"),
    ],
)
def test_missing_listing(visibility: str, missing: str) -> None:
    unknown(org_inputs(visibility) | {missing: None})


def test_missing_listing_user_owned() -> None:
    unknown(user_inputs() | {"collaborators": None})


@pytest.mark.parametrize("visibility", ["public", "private", "internal"])
def test_archived_same(visibility: str) -> None:
    expected = principals(evaluate(org_inputs(visibility)))
    inputs = org_inputs(visibility)
    inputs["repository"]["archived"] = True
    assert principals(evaluate(inputs)) == expected
    inputs["repository"]["archived"] = "not even a bool"  # not read
    assert principals(evaluate(inputs)) == expected


def test_private_fork_of_public_parent_is_private() -> None:
    repository = load("repository_org_private_fork.json")
    assert repository["fork"] is True
    assert repository["parent"]["private"] is False
    assert repository["parent"]["visibility"] == "public"
    raw = raw_org()
    raw["repository"] = repository
    inputs = from_raw(raw, repository_id=FORK_REPO_ID)
    assert principals(evaluate(inputs)) == fixture_grants()
    assert PUBLIC not in principals(evaluate(inputs))
    # Without its listings a private fork is unknown, never its parent's `public`.
    unknown(inputs | {"collaborators": None})
