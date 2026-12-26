from __future__ import annotations
import dataclasses
from collections.abc import AsyncIterator
import pytest
from brain.core import ingest
from brain.core.connector_api import ConnectorError, RateLimited
from brain.core.content_store import ContentStoreError, ContentStoreUnavailable
from brain.testing.fake_backend import revision_of
from tests.core.engine_support import make_job
from tests.core.limit_support import batch_size
from tests.core.retired_support import A1, A2_PUBLIC, B1, B2, LOOSE, HoldRig, hold_rig
pytestmark = pytest.mark.anyio

@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made: yield made

class Store:
    def __init__(self, hold):
        self.no: set[bytes] = set(); real = hold.rig.store._write
        async def write(key, data):
            if data in self.no: raise ContentStoreUnavailable()
            await real(key, data)
        hold.rig.store._write = write

async def sync(hold, n=1, job={}):
    j = job.setdefault(hold.rig.source_id, make_job("sync", hold.rig.source_id))
    try: await ingest.sync(hold.rig.env, dataclasses.replace(j, attempts=n)); return "ok"
    except (ContentStoreError, RateLimited) as e: return type(e).__name__
async def recon(hold):
    try: await hold.rig.reconcile(); return "ok"
    except (ContentStoreError, RateLimited) as e: return type(e).__name__
async def look(hold, item=B1):
    rev = (await hold.rig.current_revision(item))[0]
    ev = await hold.rig.current_evidence(item)
    return ("new" if rev == revision_of(hold.rig.backend.items[item].content) else "old", ev and ev[0], "".join([g for g in "gh" if await hold.rig.sees(item, g)]))

ACTS = {
 "edit,edit": lambda b: (b.change(B1, b"one"), b.change(B1, b"two")),
 "rename,edit": lambda b: (b.rename(B1, "docs/r.txt"), b.change(B1, b"two")),
 "edit,rename": lambda b: (b.change(B1, b"one"), b.rename(B1, "docs/r.txt")),
 "same,same": lambda b: (b.change(B1, b.items[B1].content), b.change(B1, b.items[B1].content)),
 "delete,add": lambda b: (b.delete(B1), b.add(B1, "docs/n.txt", b"back", principals=b.items[B1].principals)),
}
@pytest.mark.parametrize("act", ACTS)
@pytest.mark.parametrize("others", ["none", "one before", "one between", "one after", "three between", "three after", "limit-free three before"])
async def test_ordinary(hold, act, others):
    """Nothing of B1 itself is refused."""
    b, s = hold.rig.backend, Store(hold)
    s.no = {b"x1", b"x2", b"x3"}
    trip = lambda n: [b.change(i, c) for i, c in list(zip((B2, LOOSE, A2_PUBLIC), (b"x1", b"x2", b"x3")))[:n]]
    n = 0 if others == "none" else 1 if "one" in others else 3
    if "before" in others: trip(n)
    if "between" in others:
        k = len(b.events); ACTS[act](b); mine = b.events[k:]; del b.events[k:]; trip(n); xs = b.events[k:]; del b.events[k:]
        import dataclasses as d
        order = [mine[0], *xs, *mine[1:]]
        b.events += [d.replace(e, seq=k + 1 + i) for i, e in enumerate(order)]
    else: ACTS[act](b)
    if "after" in others: trip(n)
    out = [(await sync(hold), await look(hold)), (await sync(hold, 2), await look(hold))]
    out.append(("reconcile " + await recon(hold), await look(hold)))
    s.no = set()
    out.append(("then sync " + await sync(hold, 3), await look(hold)))
    print("\nORD", act, "|", others, "|", out)

@pytest.mark.parametrize("heal", ["sync", "reconcile", "reconcile, others refused"])
async def test_comes_back(hold, heal):
    b, s = hold.rig.backend, Store(hold)
    s.no = {b"two"}
    b.rename(B1, "docs/r.txt"); b.change(B1, b"two")
    first = True
    async def lag(name):
        nonlocal first
        hold.connector.lagging.clear()
        if first and name == B1: first = False; hold.connector.lagging[B1] = old
    old = (await hold.rig.rows("SELECT 1"))and b"content of " + B1.encode()
    hold.connector.hooks["fetch"] = lag
    out = [(await sync(hold), await look(hold)), ("reconcile " + await recon(hold), await look(hold))]
    s.no = {b"x1"} if "others" in heal else set()
    if s.no: b.change(B2, b"x1")
    out.append((heal, await (sync(hold, 2) if heal == "sync" else recon(hold)), await look(hold)))
    print("\nBACK", heal, out)

@pytest.mark.parametrize("scene", ["X refused, r2 in the next batch", "nothing refused, r2 in the next batch, store down then", "X refused, limit, r2 left out", "limit, r2 left out", "only X refused, r2 in the next batch"])
async def test_m12_100(hold, scene):
    b, s = hold.rig.backend, Store(hold)
    b.items[B1].principals = tuple(hold.rig.principal(g) for g in "gh")
    b.change(B1, b.items[B1].content)
    if scene != "limit, r2 left out" and not scene.startswith("nothing"): b.change(B2, b"x1")
    else: b.change(B2, b"fine")
    b.change(LOOSE, b"l")
    b.change(B1, b"redacted")
    s.no = {b"x1"} | ({b"redacted"} if "next" in scene and "only" not in scene else set())
    if "next" in scene: batch_size(hold, 3); hold.connector.page_size = 3
    met = 0
    async def fetch(name):
        nonlocal met
        if name == B1 and not met: met = 1; raise ConnectorError("x")
        if name == LOOSE and "limit" in scene: raise RateLimited(60)
    hold.connector.hooks["fetch"] = fetch
    out = []
    for n in range(1, 4): out.append((await sync(hold, n), await look(hold)))
    for _ in range(2): out.append(("reconcile " + await recon(hold), await look(hold)))
    print("\nM100", scene, "|", out)
