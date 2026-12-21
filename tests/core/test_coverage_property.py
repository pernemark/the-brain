"""Property test (M02-6 criterion 4): over random scripted runs of the fake connector, the six
counts always sum to the total of live assets, and every other invariant of the inventory holds
after each sync and reconcile (``tests/core/coverage_support.check``).

The scripts are seeded (``random.Random(seed)``), so a failure names its seed and replays exactly.
They add, change, rename, delete and re-create items, deny, fail, oversize and lag items, make
permission reads unknown, interrupt a sync with an unavailable store, and run syncs and
reconciles in any order, with and without a collection. Real PostgreSQL, the fake connector and
store. Synthetic data only.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from brain.core.connector_api import PermissionUnknown
from brain.core.content_store import ContentStoreUnavailable
from tests.core.coverage_support import check, states
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio

COLLECTIONS = (None, "k1", "k2")
SEEDS = range(24)
STEPS = 22


def content(rng: random.Random, counter: list[int], big: bool = False) -> bytes:
    counter[0] += 1
    text = f"version {counter[0]} " + ("x" * 90 if big else "")
    return text.encode()


async def run_script(rig: Rig, rng: random.Random) -> None:
    counter = [0]
    external = 0

    def live() -> list[str]:
        return [e for e, i in rig.backend.items.items() if not i.deleted]

    def dead() -> list[str]:
        return [e for e, i in rig.backend.items.items() if i.deleted]

    for key in ("k1", "k2"):
        rig.backend.collection(key, key)
    for step in range(STEPS):
        op = rng.choice(
            [
                "add", "add", "change", "rename", "delete", "readd", "deny", "fail", "unknown",
                "lag", "sync", "sync", "sync", "reconcile", "crash",
            ]
        )  # fmt: skip
        pool = live()
        if op == "add" or (
            op in ("change", "rename", "delete", "deny", "fail", "unknown", "lag") and not pool
        ):
            external += 1
            rig.backend.add(
                f"e{external}",
                f"docs/e{external}.txt",
                content(rng, counter, rng.random() < 0.2),
                principals=[rig.principal("g")],
                collection=rng.choice(COLLECTIONS),
            )
        elif op == "change":
            rig.backend.change(rng.choice(pool), content(rng, counter, rng.random() < 0.2))
        elif op == "rename":
            rig.backend.rename(rng.choice(pool), f"docs/renamed{step}.txt")
        elif op == "delete":
            rig.backend.delete(rng.choice(pool))
        elif op == "readd" and dead():
            ext = rng.choice(dead())
            rig.backend.add(
                ext,
                f"docs/{ext}-back.txt",
                content(rng, counter),
                principals=[rig.principal("g")],
                collection=rng.choice(COLLECTIONS),
            )
        elif op == "deny":
            ext = rng.choice(pool)
            rig.backend.denied.symmetric_difference_update({ext})
        elif op == "fail":
            ext = rng.choice(pool)
            rig.backend.failing.symmetric_difference_update({ext})
        elif op == "unknown":
            ext = rng.choice(pool)
            if ext in rig.connector.fail_permissions:
                del rig.connector.fail_permissions[ext]
            else:
                rig.connector.fail_permissions[ext] = PermissionUnknown("unreadable")
        elif op == "lag":
            ext = rng.choice(pool)
            if ext in rig.connector.lagging:
                del rig.connector.lagging[ext]
            else:
                rig.connector.lagging[ext] = rig.backend.items[ext].content
                rig.backend.change(ext, content(rng, counter))
        elif op == "crash":
            await crash_then_resume(rig, rng)
        elif op == "sync":
            await rig.sync()
        elif op == "reconcile":
            await rig.reconcile()
        if op in ("sync", "reconcile", "crash"):
            await check(rig)
    await rig.sync()
    await check(rig)
    await rig.reconcile()
    await check(rig)


async def crash_then_resume(rig: Rig, rng: random.Random) -> None:
    """A sync that dies on the n-th stored object (an unavailable store), then runs again."""
    real_put = rig.store.put
    puts = 0
    die_at = rng.randint(1, 4)

    async def dying(data: bytes, media_type: str) -> Any:
        nonlocal puts
        puts += 1
        if puts == die_at:
            raise ContentStoreUnavailable
        return await real_put(data, media_type)

    rig.store.put = dying  # type: ignore[method-assign]
    try:
        await rig.sync()
    except ContentStoreUnavailable:
        await check(rig)  # the batches that did commit are consistent on their own
    finally:
        rig.store.put = real_put  # type: ignore[method-assign]
    await rig.sync()


@pytest.mark.parametrize("seed", SEEDS)
async def test_the_six_counts_sum_to_the_live_assets_after_every_run(
    engine_url: str, seed: int
) -> None:
    rng = random.Random(seed)
    async with make_rig(engine_url, page_size=rng.choice([1, 3, 100]), max_item_bytes=60) as rig:
        await run_script(rig, rng)
        final = await check(rig)
        live = int(
            await rig.one(
                "SELECT count(*) FROM assets WHERE source_id = %s AND deleted_at IS NULL",
                rig.source_id,
            )
        )
        assert final["total"] == live == len(await states(rig))
