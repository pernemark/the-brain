"""M05-8 criterion 8: thread evidence through the permission rule. Synthetic values only.

Tests (not ``src``) may import ``brain.permissions``: the decision is the core's, from the evidence
``permissions()`` gives for an issue or pull request (its repository's, decision 7).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from brain.core.connector_api import PermissionEvidence, Principal, Registry
from brain.core.item_reads import UNKNOWN, read_permissions
from brain.core.principals import Subject
from brain.permissions.permission_policy import AssetFacts, Decision, Freshness, decide
from brain.permissions.scope_policy import EffectiveScope
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.sync_support import (
    collaborator,
    ok,
    permission_exchanges,
    repo_url,
    run,
)
from tests.connectors.github.thread_support import ALPHA, issue, pull, ref, repo, thread_url

pytestmark = pytest.mark.anyio
SOURCE = UUID("00000000-0000-4000-8000-000000000058")
WINDOW = 6 * 3600
FRESHNESS = Freshness(default_seconds=60, overrides={"github": WINDOW})
USER_7 = "github:user/github.com/7"
USER_8 = "github:user/github.com/8"
GHES_7 = "github:user/ghes.example.test/7"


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


def decision(evidence: PermissionEvidence, *held: str, after: float = 60) -> Decision:
    caller = Subject("user", "synthetic-caller", [Principal(value) for value in held])
    scope = EffectiveScope(frozenset({SOURCE}), caller.principals, narrowed=False)
    now = evidence.read_at + timedelta(seconds=after)
    return decide(caller, scope, facts(evidence), now, freshness=FRESHNESS)


def bound(kind: str, users: list[int]) -> list[Exchange]:
    evidence = permission_exchanges(ALPHA, repo(ALPHA), [collaborator(n) for n in users], [])
    record = issue(5) if kind == "issue" else pull(5)
    return [*evidence, ok(thread_url(kind, ALPHA, 5), record)]


async def test_collaborator_sees_thread_until_removed() -> None:
    shared = bound("pull", [7])[-1:]  # the repository is read once for both (M05-22)
    built = run([*bound("issue", [7]), *shared, *bound("issue", [8])])
    issue_evidence = await built.connector.permissions(built.source, ref("issue", 5))
    pull_evidence = await built.connector.permissions(built.source, ref("pull", 5))
    for evidence in (issue_evidence, pull_evidence):
        assert decision(evidence, USER_7).visible
        assert decision(evidence, USER_8).reason == "no_grant"
    built.later()
    removed = await built.connector.permissions(built.source, ref("issue", 5))  # 7 removed
    assert decision(removed, USER_7).reason == "no_grant"
    assert decision(removed, USER_8).visible
    built.transport.assert_all_used()


async def test_other_instance_holds_no_grant() -> None:
    built = run(bound("issue", [7]))
    evidence = await built.connector.permissions(built.source, ref("issue", 5))
    assert decision(evidence, GHES_7).reason == "no_grant"
    assert decision(evidence, USER_7).visible


async def test_unbound_thread_is_unknown_evidence() -> None:
    """The transfer case: the read raises, so no ``AssetFacts`` exists; the engine's read gives
    ``unknown`` evidence, which the rule never shows."""
    moved = issue(5, name="beta")
    evidence = permission_exchanges(ALPHA, repo(ALPHA), [collaborator(7)], [])
    built = run([*evidence, ok(thread_url("issue", ALPHA, 5), moved)])
    registry = Registry()
    registry.register("github", lambda: built.connector)
    checked = registry.get("github")()
    read = await read_permissions(checked, built.source, ref("issue", 5), lambda: datetime.now(UTC))
    assert read.status == UNKNOWN
    assert read.principals == ()
    assert read.read_at is None
    unknown = replace(facts(PermissionEvidence([USER_7], datetime.now(UTC))), status=UNKNOWN)
    caller = Subject("user", "synthetic-caller", [Principal(USER_7)])
    scope = EffectiveScope(frozenset({SOURCE}), caller.principals, narrowed=False)
    verdict = decide(caller, scope, unknown, datetime.now(UTC), freshness=FRESHNESS)
    assert verdict.reason == "evidence_unknown"
    assert not verdict.visible
    assert repo_url(ALPHA) in built.urls()


@pytest.mark.parametrize("kind", ["issue", "pull"])
async def test_stale_after_window(kind: str) -> None:
    built = run(bound(kind, [7]))
    evidence = await built.connector.permissions(built.source, ref(kind, 5))
    assert decision(evidence, USER_7, after=WINDOW - 1).visible
    assert decision(evidence, USER_7, after=WINDOW).reason == "evidence_stale"
