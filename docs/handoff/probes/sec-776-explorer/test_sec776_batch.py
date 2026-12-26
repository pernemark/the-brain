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

@pytest.mark.parametrize("seed", range(A, B))
async def test_opened_by_a_refusal(engine_url: str, seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """One job at a time, faults at the source: who sees an item after an attempt that did not store
    an entry of it saw it before the attempt. The gap of M12-100 is left out: not asserted."""
    from brain.core import ingest_writes, ingest_item, reconcile_write
    out: set[str] = set()
    from brain.core import ingest
    batch = ingest._batch
    real = ingest_writes.not_stored
    async def ns(ctx, conn, change, connector):
        await real(ctx, conn, change, connector); out.add(change.external_id)
    monkeypatch.setattr(ingest_item, "not_stored", ns)
    if os.environ.get("SEC_MUT") == "forget":
        async def forget(ctx, conn, change, connector):
            ctx.applied.clear(); await ns(ctx, conn, change, connector)
        monkeypatch.setattr(ingest_item, "not_stored", forget)
    async with hold_rig(engine_url, Grouped if seed % 2 else Scripted) as hold:
        world = s.World(hold, seed, False, False); world.errors = True
        async def nobody_gains():
            return await world.seen()
        world.nobody_gains = nobody_gains
        async def withdrawn(): pass
        world.withdrawn = withdrawn
        run = world.run
        async def checked(tries):
            out.clear(); before = {}; first = {}; n_b = [0]
            async def one(env, ctx):
                out.clear(); now = await world.seen(); before.clear(); before.update(now); n_b[0] += 1
                if n_b[0] == 1: first.update(now)
                return await batch(env, ctx)
            monkeypatch.setattr(ingest, "_batch", one)
            end = await run(tries)
            after = await world.seen()
            for n in out & after.keys():
                s.stat("not stored, checked")
                if not after[n][2] <= first.get(n, (b"", "", set()))[2]: s.stat(f"opened in batch < {n_b[0]}")
                assert after[n][2] <= before.get(n, (b"", "", set()))[2], world.story(f"OPENED {n} {before.get(n)} {after[n]}")
            return end
        world.run = checked
        await world.play(20)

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
    if MUT in ("", "forget"): return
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

