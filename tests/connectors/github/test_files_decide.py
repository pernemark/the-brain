"""M05-4 criterion 9: a file's evidence through the permission rule. Synthetic only.

Tests (not ``src``) may import ``brain.permissions``: the decision is the core's, from the evidence
``permissions()`` gives for a file item (its repository's, decision 11). Since M05-13 that needs
the file at the head of the repository's mirror, so the mirrors here hold it.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from brain.core.connector_api import PermissionEvidence, Principal
from brain.core.principals import Subject
from brain.permissions.permission_policy import AssetFacts, Decision, Freshness, decide
from brain.permissions.scope_policy import EffectiveScope
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.presence_support import file_ref, mirrored
from tests.connectors.github.sync_support import (
    collaborator,
    permission_exchanges,
    record,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
SOURCE = UUID("00000000-0000-4000-8000-000000000054")
FRESHNESS = Freshness(default_seconds=60, overrides={"github": 6 * 3600})
FILE_1001 = file_ref("docs/guide.md")
USER_7 = "github:user/github.com/7"
USER_70 = "github:user/github.com/70"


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


def decision(evidence: PermissionEvidence, *held: str) -> Decision:
    caller = Subject("user", "synthetic-caller", [Principal(value) for value in held])
    scope = EffectiveScope(frozenset({SOURCE}), caller.principals, narrowed=False)
    return decide(
        caller, scope, facts(evidence), evidence.read_at + timedelta(minutes=1), freshness=FRESHNESS
    )


async def test_file_evidence_decides(tmp_path: Path) -> None:
    value = record(1001)
    exchanges = [
        *permission_exchanges(1001, value, [collaborator(7), collaborator(8)], []),
        *permission_exchanges(1001, value, [collaborator(8)], []),
        *permission_exchanges(1002, record(1002), [collaborator(70)], []),
    ]
    guide = {b"docs/guide.md": b"synthetic guide\n"}
    built = await mirrored(tmp_path, exchanges, {1001: guide, 1002: guide})
    before = await built.connector.permissions(built.source, FILE_1001)
    assert decision(before, USER_7).visible
    built.later()  # within the minute the read is shared (M05-22)
    after = await built.connector.permissions(built.source, FILE_1001)  # 7 removed upstream
    assert decision(after, USER_7).reason == "no_grant"
    assert decision(after, "github:user/github.com/8").visible
    # The other repository's collaborator holds no grant on this repository's file.
    other = await built.connector.permissions(built.source, file_ref("docs/guide.md", 1002))
    assert decision(other, USER_70).visible
    assert decision(before, USER_70).reason == "no_grant"
    built.transport.assert_all_used()
