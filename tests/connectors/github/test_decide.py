"""M05-1 criterion 10: the mapping's evidence through the permission rule. Synthetic only.

Tests (not ``src``) may import ``brain.permissions``: the decision is the core's, from the evidence
this mapping gives.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.connectors.github.support import (
    HOST,
    evaluate,
    from_raw,
    org_inputs,
    raw_org,
    team,
    user,
)

from brain.core.connector_api import PermissionEvidence, Principal
from brain.core.principals import Subject
from brain.permissions.permission_policy import AssetFacts, Decision, Freshness, decide
from brain.permissions.scope_policy import EffectiveScope

SOURCE = UUID("00000000-0000-4000-8000-000000000051")
WINDOW = timedelta(hours=6)
FRESHNESS = Freshness(default_seconds=60, overrides={"github": int(WINDOW.total_seconds())})


def facts(evidence: PermissionEvidence) -> AssetFacts:
    return AssetFacts(
        asset_id=uuid4(),
        source_id=SOURCE,
        connector_type="github",
        source_enabled=True,
        deleted=False,
        evidence_id=uuid4(),
        status="known",
        principals=tuple(evidence.principal_strings()),
        read_at=evidence.read_at,
    )


def subject(*held: str) -> Subject:
    return Subject("user", "synthetic-caller", [Principal(value) for value in held])


def decision(
    evidence: PermissionEvidence, held: tuple[str, ...], after: timedelta = timedelta(minutes=1)
) -> Decision:
    caller = subject(*held)
    scope = EffectiveScope(frozenset({SOURCE}), caller.principals, narrowed=False)
    now: datetime = evidence.read_at + after
    return decide(caller, scope, facts(evidence), now, freshness=FRESHNESS)


def test_collaborator_sees_then_revoked() -> None:
    raw = raw_org()
    assert decision(evaluate(from_raw(raw)), (user(7),)).visible
    raw["collaborators"] = [entry for entry in raw["collaborators"] if entry["id"] != 7]
    assert decision(evaluate(from_raw(raw)), (user(7),)).reason == "no_grant"
    assert decision(evaluate(from_raw(raw)), (user(8),)).visible


def test_nested_team_member_sees() -> None:
    evidence = evaluate(org_inputs())
    assert decision(evidence, (team(12),)).visible  # team 10's grandchild
    assert decision(evidence, (team(13),)).visible
    assert decision(evidence, (team(15),)).reason == "no_grant"  # a sibling of team 10
    assert decision(evidence, (team(1),)).reason == "no_grant"  # the parent of team 10


LOOK_ALIKES = {
    "upper-host": "github:user/GitHub.com/7",
    "leading-zero": "github:user/github.com/07",
    "other-host": "github:user/code.example.test/7",
    "other-kind": "github:team/github.com/7",
    "org-members-kind": "github:org-members/github.com/7",
    "no-host": "github:user/7",
    "trailing-dot-host": "github:user/github.com./7",
    "other-namespace": "gitlab:user/github.com/7",
}


@pytest.mark.parametrize("held", LOOK_ALIKES.values(), ids=LOOK_ALIKES.keys())
def test_look_alikes_never_match(held: str) -> None:
    raw = raw_org()
    raw["collaborators"] = [entry for entry in raw["collaborators"] if entry["id"] == 7]
    raw["teams"] = []
    evidence = evaluate(from_raw(raw, team_tree=None))
    assert decision(evidence, (user(7),)).visible
    assert decision(evidence, (held,)).reason == "no_grant"


def test_public_hosts() -> None:
    anonymous = evaluate(org_inputs("public"))
    assert decision(anonymous, ()).visible  # any subject, holding only its own principal
    assert decision(anonymous, (user(99),)).visible
    private_mode: dict[str, Any] = org_inputs("public") | {"anonymous_public": False}
    evidence = evaluate(private_mode)
    assert decision(evidence, ()).reason == "no_grant"
    assert decision(evidence, (user(7),)).reason == "no_grant"
    assert decision(evidence, (f"github:instance-users/{HOST}",)).visible
    assert decision(evidence, ("github:instance-users/code.example.test",)).reason == "no_grant"


def test_stale_after_window() -> None:
    evidence = evaluate(org_inputs())
    assert decision(evidence, (user(7),), WINDOW - timedelta(seconds=1)).visible
    assert decision(evidence, (user(7),), WINDOW).reason == "evidence_stale"
    public = evaluate(org_inputs("public"))
    assert decision(public, (), WINDOW).reason == "evidence_stale"
