"""M05-3 criterion 9: evidence read by ``repository_permissions`` through the permission rule.

Tests (not ``src``) may import ``brain.permissions``: the decision is the core's.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from brain.core.connector_api import PermissionEvidence
from tests.connectors.github.sync_support import (
    API,
    GHES_API,
    collaborator,
    config,
    permission_exchanges,
    record,
    ref,
    run,
)
from tests.connectors.github.test_decide import WINDOW, decision

pytestmark = pytest.mark.anyio


async def _evidence(*collaborators: int, api: str = API) -> PermissionEvidence:
    entries = [collaborator(n) for n in collaborators]
    exchanges = permission_exchanges(1001, record(1001), entries, [], api=api)
    built = run(exchanges, settings=config(api_url=api))
    return await built.connector.permissions(built.source, ref(1001, built))


async def test_collaborator_sees_then_removed() -> None:
    before = await _evidence(7, 8)
    assert decision(before, ("github:user/github.com/7",)).visible
    after = await _evidence(8)
    assert decision(after, ("github:user/github.com/7",)).reason == "no_grant"
    assert decision(after, ("github:user/github.com/8",)).visible


async def test_other_host_never_matches() -> None:
    from_github = await _evidence(7)
    assert decision(from_github, ("github:user/ghes.example.test/7",)).reason == "no_grant"
    from_ghes = await _evidence(7, api=GHES_API)
    assert decision(from_ghes, ("github:user/ghes.example.test/7",)).visible
    assert decision(from_ghes, ("github:user/github.com/7",)).reason == "no_grant"


async def test_stale_after_window() -> None:
    evidence = await _evidence(7)
    held = ("github:user/github.com/7",)
    assert decision(evidence, held, WINDOW - timedelta(seconds=1)).visible
    assert decision(evidence, held, WINDOW).reason == "evidence_stale"
