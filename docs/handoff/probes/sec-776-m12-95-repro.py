from __future__ import annotations
import dataclasses
from collections.abc import AsyncIterator
import pytest
from brain.core import ingest
from brain.core.connector_api import ConnectorError, ItemDenied
from brain.core.content_store import ContentStoreUnavailable
from tests.core.engine_support import make_job
from tests.core.retired_support import B1, HoldRig, hold_rig

pytestmark = pytest.mark.anyio

@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made

@pytest.mark.parametrize("first", ["rename", "same revision"])
@pytest.mark.parametrize("fault", ["error", "denied", "lagging", "none"])
@pytest.mark.parametrize("refuse", [True, False])
@pytest.mark.parametrize("at", [1, 3])
async def test_two_entries(hold: HoldRig, fault: str, refuse: bool, first: str, at: int) -> None:
    b, rig = hold.rig.backend, hold.rig
    old = b.items[B1].content                       # stored, for g only
    if first == "rename":
        b.rename(B1, "docs/renamed.txt")            # e1 names the stored revision
    else:
        b.change(B1, old)
    b.items[B1].principals = (rig.principal("g"), rig.principal("h"))
    b.change(B1, b"redacted")                       # e2: redacted, and open to h
    down = refuse
    real = rig.store._write
    async def write(key: str, data: bytes) -> None:
        if down and data == b"redacted": raise ContentStoreUnavailable()
        await real(key, data)
    rig.store._write = write  # type: ignore[method-assign]
    attempt = calls = 0
    async def fetch(name: str) -> None:
        nonlocal calls
        calls += 1
        hold.connector.lagging.clear()
        if name == B1 and attempt == at and calls == 1:  # one passing fault at the source
            if fault == "error": raise ConnectorError("x")
            if fault == "denied": raise ItemDenied("x")
            if fault == "lagging": hold.connector.lagging[B1] = old
    hold.connector.hooks["fetch"] = fetch
    job, seen = make_job("sync", rig.source_id), []
    for n in range(1, 6):
        attempt, calls = n, 0
        try:
            await ingest.sync(rig.env, dataclasses.replace(job, attempts=n))
            end = "ok"
        except ContentStoreUnavailable:
            end = "refused"
        text = "old" if (await rig.current_revision(B1))[0] == __import__("brain.testing.fake_connector", fromlist=["x"]).revision_of(old) else "new"
        seen.append((end, text, "h sees" if await rig.sees(B1, "h") else "-"))
        if end == "ok": break
    for _ in range(2):
        try: await rig.reconcile()
        except ContentStoreUnavailable: pass
    seen.append(("two reconciles", (await rig.current_revision(B1))[1], "h sees" if await rig.sees(B1, "h") else "-"))
    print("\nRES", first, "|", fault, "| refuse", refuse, "| at", at, "|", seen)
