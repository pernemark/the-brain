from __future__ import annotations
import os
import pytest
from tests.core import sec776_random as s
from tests.core.group_support import Grouped
from tests.core.retired_support import hold_rig
from tests.core.text_support import Scripted

pytestmark = pytest.mark.anyio
A, B = int(os.environ.get("SEC_A", "0")), int(os.environ.get("SEC_B", "10"))
MODE = os.environ.get("SEC_MODE", "seq,conc,retire").split(",")

@pytest.mark.parametrize("mode", MODE)
@pytest.mark.parametrize("seed", range(A, B))
async def test_random(engine_url: str, seed: int, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with hold_rig(engine_url, Grouped if seed % 2 else Scripted) as hold:
        world = s.World(hold, seed, mode != "seq", mode == "retire")
        world.errors = mode == "err"
        s.exempt_plain_reads(world, monkeypatch)
        await world.play(14)

def test_zz_stats() -> None:
    print("\nSTATS", dict(sorted(s.STATS.items())))

MUT = os.environ.get("SEC_MUT", "")

@pytest.fixture(autouse=True)
def mutant(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.core import ingest_writes, item_writes, reconcile_evidence, reconcile_write
    from brain.core.catalog import evidence
    if MUT == "as_is":
        monkeypatch.setattr(reconcile_evidence, "record_withdrawal", item_writes.record_read)
        monkeypatch.setattr(ingest_writes, "record_withdrawal", item_writes.record_read)
    if MUT == "stale_as_is":
        real = reconcile_evidence.evidence_only
        async def eo(w, conn, read, current, *, not_stored):
            import sys
            stale = sys._getframe(1).f_code.co_name == "write_unit"
            await real(w, conn, read, current, not_stored=not_stored and not stale)
        monkeypatch.setattr(reconcile_evidence, "evidence_only", eo)
        monkeypatch.setattr(reconcile_write, "evidence_only", eo)
    if MUT == "sync_no_read":
        async def none(*a): return None
        monkeypatch.setattr(evidence, "known_asset", none)
    if MUT == "nobody_new_only":
        real2 = evidence.lacks_a_principal
        async def rw(conn, asset, read, counts):
            if read.status == "known":
                held = await evidence._known_principals(conn, asset)
                if held is not None and real2(held, read.principals):
                    return
            await item_writes.record_withdrawal(conn, asset, read, counts)
        monkeypatch.setattr(reconcile_evidence, "record_withdrawal", rw)
        monkeypatch.setattr(ingest_writes, "record_withdrawal", rw)

@pytest.fixture(autouse=True)
def tried_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    """An experiment: a sync entry whose fetch brought no content only takes away."""
    if os.environ.get("SEC_FIX"):
        from brain.core import ingest_item, item_writes
        import sys
        async def rr(conn, asset, read, counts):
            f = sys._getframe(1).f_locals["fetch"]
            await (item_writes.record_read if f.content is not None else item_writes.record_withdrawal)(conn, asset, read, counts)
        monkeypatch.setattr(ingest_item, "record_read", rr)

@pytest.fixture(autouse=True)
def traced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every write of a revision or of evidence, and every fetch, goes into the world's log."""
    from brain.core import store_refusals
    from brain.core.catalog import assets as a, evidence as e
    made: list[s.World] = []
    init = s.World.__init__
    def __init__(self, *args, **kw):
        init(self, *args, **kw); made.append(self)
    monkeypatch.setattr(s.World, "__init__", __init__)
    names: dict[object, str] = {}
    def say(text: str) -> None:
        job = s.JOB.get()
        if made: made[-1].log.append(f"    t{made[-1].tick} [{job.kind if job else '-'}] {text}")
    def text_of(rev): return made[-1].text_of.get(rev) if made else None
    ap = a.apply_change
    async def apply_change(conn, change):
        done = await ap(conn, change)
        names[done.asset_id] = change.external_id
        r = change.revision
        say(f"{change.external_id}: apply {change.kind} {change.change_key} path {change.path} rev {r and text_of(r.source_revision)} {r and r.crawl_status} applied {done.applied}")
        return done
    monkeypatch.setattr(a, "apply_change", apply_change)
    w = e._write
    async def write(conn, asset_id, status, stored, read_at, **kw):
        done = await w(conn, asset_id, status, stored, read_at, **kw)
        say(f"{names.get(asset_id)}: evidence {status} {[p.split('/')[-1] for p in stored]} current {done.is_current}")
        return done
    monkeypatch.setattr(e, "_write", write)
    f = store_refusals.Refusals.fetch
    async def fetch(self, c, src, ref, store, meter):
        got = await f(self, c, src, ref, store, meter)
        say(f"{ref.external_id}: fetch -> {'NOT STORED' if got is None else got.status} {got and got.content and text_of(got.content.source_revision)}")
        return got
    monkeypatch.setattr(store_refusals.Refusals, "fetch", fetch)
