"""No store refusal anywhere. h may see 'redacted' only; the old text was for g alone."""
from __future__ import annotations
from collections.abc import AsyncIterator
import pytest
from brain.core.connector_api import ConnectorError, ItemDenied
from brain.testing.fake_backend import revision_of
from tests.core.retired_support import B1, HoldRig, hold_rig

pytestmark = pytest.mark.anyio

@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made

@pytest.mark.parametrize("fault", [ConnectorError, ItemDenied, None])
@pytest.mark.parametrize("entries", [1, 2])
@pytest.mark.parametrize("last", ["no entry for the new text", "its fetch errs too"])
async def test_no_refusal(hold: HoldRig, fault, entries: int, last: str) -> None:
    b, rig = hold.rig.backend, hold.rig
    old = b.items[B1].content
    for _ in range(entries):
        b.change(B1, old)                    # entries that name the stored revision
    b.items[B1].principals = (rig.principal("g"), rig.principal("h"))
    if last.startswith("no"):
        b.items[B1].content = b"redacted"    # the source has moved on; its entry is not in this page
    else:
        b.change(B1, b"redacted")
    calls = 0
    async def fetch(name: str) -> None:
        nonlocal calls
        if name == B1:
            calls += 1
            if fault and calls >= entries: raise fault("x")
    hold.connector.hooks["fetch"] = fetch
    await rig.sync()
    rev, status = await rig.current_revision(B1)
    print("\nRES entries", entries, "|", fault and fault.__name__, "|", last, "|", "old text" if rev == revision_of(old) else "new", status, "| h sees" if await rig.sees(B1, "h") else "| -")
