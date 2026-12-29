"""Path, title and link of a ``fetch`` that got no yes (``docs/work/M12-100.md``, amendment 3,
points 13 to 16).

SYNTHETIC FIXTURES. ``g`` reads before and after, ``x`` only while the item is shut off at the
place, under the title or with the link in question, ``h`` is let in afterwards.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import ConnectorError, ItemRef, Source
from tests.core.confirm_support import CLEAN, KINDS, Calling, open_to
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio

PLACE, CLOSED, THIRD = "docs/a.md", "docs/closed.md", "docs/third.md"
VALUES = {
    "path": (PLACE, CLOSED, THIRD),
    "title": ("Synthetic", "Synthetic closed", "Synthetic third"),
    "link": (
        "https://example.invalid/a",
        "https://example.invalid/closed",
        "https://example.invalid/third",
    ),
    "removed title": ("Synthetic", "", ""),
}


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


def put(rig: Rig, what: str, value: str) -> None:
    connector: Any = rig.connector
    if what == "path":
        rig.backend.rename("a", value)
    elif what == "link":
        connector.links["a"] = value
    else:
        connector.titles["a"] = value


async def stored(rig: Rig) -> tuple[str, str | None, str]:
    row = await rig.one(
        "SELECT ROW(path, title, canonical_url)::text, path, title, canonical_url "
        "FROM assets WHERE source_id = %s AND external_id = %s",
        rig.source_id,
        "a",
    )
    return row[1], row[2], row[3]


async def coverage(rig: Rig) -> str:
    return str(
        await rig.one(
            "SELECT c.state FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
            "WHERE a.source_id = %s AND a.external_id = %s",
            rig.source_id,
            "a",
        )
    )


def fail_fetch_from(rig: Rig, number: int) -> None:
    """Every ``fetch`` from the ``number``-th on fails."""
    original, seen = rig.connector.fetch, [0]

    async def fetch(source: Source, ref: ItemRef) -> Any:
        seen[0] += 1
        if seen[0] >= number:
            raise ConnectorError("synthetic")
        return await original(source, ref)

    rig.connector.fetch = fetch  # type: ignore[method-assign, assignment]


async def reach_a_fetch(rig: Rig, handler: str) -> None:
    """A reconcile fetches an item whose title or link alone changed only while it is behind."""
    if handler == "reconcile":
        rig.connector.fail_fetch["a"] = ConnectorError("synthetic")
        rig.backend.change("a", CLEAN)
        await rig.sync()
        rig.connector.fail_fetch.clear()


@pytest.mark.parametrize("failing", ["no", "the question", "second fetch"])
@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("what", list(VALUES))
async def test_held_without_a_yes(rig: Rig, what: str, handler: str, failing: str) -> None:
    """Mutations: path, title and link each left out of point 13, title and link of point 15."""
    before, shut, third = VALUES[what]
    calls = isinstance(rig.connector, Calling)
    if what == "path":
        put(rig, "title", "Synthetic")  # the fake would take the title from the path
    else:
        put(rig, what, before)
    rig.add("a", CLEAN, "g", path=PLACE)
    await rig.sync()
    held = await stored(rig)
    await reach_a_fetch(rig, handler)
    put(rig, what, shut)
    rig.backend.change("a", CLEAN)  # an event at the same revision
    open_to(rig, "a", "x")

    reads: list[int] = []

    async def move(external_id: str) -> None:
        if not reads:
            if what != "removed title":
                put(rig, what, third)
            elif not calls:
                put(rig, what, "Synthetic third")
            open_to(rig, "a", "g", "h")
            if calls:
                connector: Any = rig.connector
                if failing == "the question":
                    connector.fail_gives = ConnectorError("synthetic")
                else:
                    connector.refuse = True
                if failing == "second fetch":
                    rig.connector.fail_fetch["a"] = ConnectorError("synthetic")
            elif failing == "the question":
                rig.connector.fail_fetch["a"] = ConnectorError("synthetic")
            elif failing == "second fetch":
                fail_fetch_from(rig, 2)  # the question is the first from here on
        elif not calls and failing == "no":  # it moves on at every read: a second no
            put(rig, what, f"{third}-{len(reads)}")
        reads.append(1)

    rig.connector.hooks["permissions"] = move
    original = rig.connector.fetch
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert reads
    assert await stored(rig) == held
    assert await rig.sees("a", "g")
    assert not await rig.sees("a", "h")
    assert not await rig.sees("a", "x")
    assert await coverage(rig) == "stale"
    rig.connector.hooks.clear()
    rig.connector.fail_fetch.clear()
    rig.connector.fetch = original  # type: ignore[method-assign]
    if calls:
        connector: Any = rig.connector
        connector.fail_gives, connector.refuse = None, False
    await rig.reconcile()
    assert await rig.sees("a", "g")
    assert await rig.sees("a", "h")
    assert await stored(rig) != held
    assert await coverage(rig) == "indexed"


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_an_unchanged_item_without_a_yes_is_written(rig: Rig, handler: str) -> None:
    """Nothing of it is new, so nothing is held back and it is not ``stale``."""
    rig.add("a", CLEAN, "g", path=PLACE)
    await rig.sync()
    held = await stored(rig)
    await reach_a_fetch(rig, handler)
    rig.backend.change("a", CLEAN)
    connector: Any = rig.connector
    if isinstance(connector, Calling):
        connector.refuse = True
    else:

        async def fail_the_question(external_id: str) -> None:
            connector.fail_fetch[external_id] = ConnectorError("synthetic")

        connector.hooks["permissions"] = fail_the_question
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert await stored(rig) == held
    assert await rig.sees("a", "g")
    assert await coverage(rig) == "indexed"
