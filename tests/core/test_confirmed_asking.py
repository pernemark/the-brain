"""What is asked, how often, and what a limit leaves (``docs/work/M12-100.md`` criteria 6, 7, 8 and
9), over the real ``sync`` and ``reconcile`` handlers and real PostgreSQL. SYNTHETIC FIXTURES.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core import reconcile, reconcile_write
from brain.core.connector_api import RateLimited
from tests.core.confirm_support import CLEAN, KINDS, SECRET, Calling, Callless, open_to, text_of
from tests.core.engine_support import Rig, make_job, make_rig

pytestmark = pytest.mark.anyio
ASKING = [kind for kind in KINDS if kind is not Callless]


@pytest.fixture(params=ASKING, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


def asked(rig: Rig) -> list[list[str]]:
    connector = rig.connector
    assert isinstance(connector, Calling)
    return connector.asked


async def stored(rig: Rig, count: int) -> list[str]:
    names = [f"i{n:03d}" for n in range(count)]
    for name in names:
        rig.add(name, b"text " + name.encode(), "g")
    await rig.sync()
    asked(rig).clear()
    return names


def opened(rig: Rig, names: list[str]) -> None:
    for name in names:
        open_to(rig, name, "g", "h")


async def seen_by_h(rig: Rig, names: list[str]) -> list[str]:
    return [name for name in names if await rig.sees(name, "h")]


# --- criterion 6 ----------------------------------------------------------------------------------


async def test_nothing_is_asked_where_nobody_is_new(rig: Rig) -> None:
    """Mutation: asked for every item."""
    names = await stored(rig, 5)
    open_to(rig, names[0], "g")
    await rig.reconcile()
    assert asked(rig) == []


@pytest.mark.parametrize("count", [3, 120])
async def test_never_more_than_fifty_at_once(rig: Rig, count: int) -> None:
    names = await stored(rig, count)
    opened(rig, names)
    await rig.reconcile()
    assert max(len(call) for call in asked(rig)) <= 50
    assert sorted(ext for call in asked(rig) for ext in call) == names
    assert await seen_by_h(rig, names) == names


async def test_the_question_comes_after_the_permissions_and_before_the_write(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: asked before the permissions are read."""
    names = await stored(rig, 3)
    opened(rig, names)
    order: list[str] = []
    write = reconcile_write.write_unit

    async def written(w: Any, conn: Any, unit: Any) -> None:
        order.append("write")
        await write(w, conn, unit)

    async def happened(kind: str) -> Any:
        async def hook(*args: Any) -> None:
            order.append(kind)

        return hook

    monkeypatch.setattr(reconcile_write, "write_unit", written)
    monkeypatch.setattr(reconcile, "write_unit", written, raising=False)
    rig.connector.hooks["permissions_read"] = await happened("read")
    rig.connector.hooks["gives"] = await happened("ask")
    await rig.reconcile()
    assert order.index("ask") > max(n for n, kind in enumerate(order) if kind == "read")


@pytest.mark.parametrize("second", ["changed", "deleted"])
async def test_two_entries_of_one_item_are_written_in_their_order(rig: Rig, second: str) -> None:
    """Mutation: the group not ended before the second entry."""
    rig.add("a", b"one", "g")
    await rig.sync()
    asked(rig).clear()
    rig.backend.change("a", b"two")
    if second == "changed":
        rig.backend.change("a", b"three")
    else:
        rig.backend.delete("a")
    await rig.sync()
    assert all(len(call) == len(set(call)) for call in asked(rig))
    kinds = [kind for kind, _ in await rig.changes("a")]
    if second == "changed":
        assert kinds == ["added", "changed", "changed"]
        assert await text_of(rig, "a") == b"three"
    else:
        assert "deleted" in kinds
        assert not await rig.sees("a", "g")


# --- criterion 7 ----------------------------------------------------------------------------------


async def test_each_attempt_records_what_it_has_confirmed(engine_url: str) -> None:
    """A source with room for 140 permission reads in an attempt, two for an item that was opened
    (M12-104), and 130 items that were opened.
    Mutation: asked once at the end of a slice."""
    async with make_rig(engine_url, connector_cls=Calling) as rig:
        names = await stored(rig, 130)
        opened(rig, names)
        job = make_job("reconcile", rig.source_id)
        job = dataclasses.replace(job, created_at=rig.clock())
        for attempt in range(1, 6):
            left = 140

            async def limited(external_id: str) -> None:
                nonlocal left
                if left == 0:
                    raise RateLimited(1)
                left -= 1

            rig.connector.hooks["permissions"] = limited
            try:
                await reconcile.reconcile(rig.env, dataclasses.replace(job, attempts=attempt))
                break
            except RateLimited:
                # the second attempt asks for 12 at once, then 24 (M12-116)
                assert len(await seen_by_h(rig, names)) >= (50, 50 + 12 + 24)[attempt - 1]
        assert await seen_by_h(rig, names) == names


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("who", ["withdrawn", "let in", "both"])
async def test_a_limit_at_the_question(rig: Rig, handler: str, who: str) -> None:
    """Mutation: nothing written of an item that waits when a limit comes."""
    rig.add("a", b"one", "g", "x")
    await rig.sync()
    given = {"withdrawn": ("x",), "let in": ("g", "x", "h"), "both": ("x", "h")}[who]
    open_to(rig, "a", *given)
    if handler == "sync" or who != "withdrawn":
        rig.backend.change("a", b"two")
    revision = await rig.current_revision("a")

    async def limit(*args: Any) -> None:
        raise RateLimited(1)

    rig.connector.hooks["gives"] = limit
    run = rig.sync if handler == "sync" else rig.reconcile
    if who == "withdrawn" and handler == "reconcile":
        await run()  # nobody is new: nothing is asked
    else:
        with pytest.raises(RateLimited):
            await run()
        assert await rig.current_revision("a") == revision
    assert await rig.sees("a", "g") is (who == "let in")
    assert not await rig.sees("a", "h")
    rig.connector.hooks.clear()
    await run()
    assert await rig.sees("a", "g") is (who == "let in")
    assert await rig.sees("a", "h") is (who != "withdrawn")


# --- criterion 9 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("when", ["before the write", "after the write"])
async def test_an_attempt_that_ends_at_the_write_is_repeated(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    rig.add("a", SECRET, "g")
    await rig.sync()
    rig.backend.change("a", CLEAN)
    open_to(rig, "a", "g", "h")
    write = reconcile_write.write_unit

    async def broken(w: Any, conn: Any, unit: Any) -> None:
        if when == "after the write":
            await write(w, conn, unit)
        raise OSError("synthetic")

    job = make_job("reconcile", rig.source_id)
    job = dataclasses.replace(job, created_at=rig.clock())
    with monkeypatch.context() as patched:
        patched.setattr("brain.core.reconcile_unit.write_unit", broken, raising=False)
        patched.setattr(reconcile_write, "write_unit", broken)
        patched.setattr(reconcile, "write_unit", broken, raising=False)
        with pytest.raises(OSError, match="synthetic"):
            await reconcile.reconcile(rig.env, job)
    await reconcile.reconcile(rig.env, dataclasses.replace(job, attempts=2))
    assert await rig.sees("a", "h")
    assert await text_of(rig, "a") == CLEAN
