"""The ordinary days of ``docs/work/M12-100.md`` criterion 4: what the second ``fetch`` answers,
an item that stays unconfirmed, and one that was skipped. SYNTHETIC FIXTURES.

Every scene for a connector with ``still_gives``, one without it and one with ``permissions_of``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import ConnectorError, ItemDenied, ItemGone, ItemTooLarge
from tests.core.confirm_support import CLEAN, KINDS, SECRET, Calling, open_to, text_of
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio
HANDLERS = ("sync", "reconcile")


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


async def run(rig: Rig, handler: str) -> None:
    await (rig.sync() if handler == "sync" else rig.reconcile())


async def seen(rig: Rig, ext: str = "a") -> str:
    return "".join([group for group in "gxh" if await rig.sees(ext, group)])


def written_after_the_read(rig: Rig, ext: str, then: type[Exception] | None) -> None:
    """``ext`` is written once after its first read of the permissions, so it is fetched a second
    time; that ``fetch`` raises ``then``."""

    async def write(external_id: str) -> None:
        if external_id != ext:
            return
        del rig.connector.hooks["permissions_read"]
        rig.backend.change(ext, CLEAN)
        if then is not None:

            async def fail(fetched: str) -> None:
                if fetched != ext:
                    return
                calls.append(fetched)
                if len(calls) == second:
                    raise then("synthetic")

            calls: list[str] = []
            # without the call the question is a fetch too, and comes first
            second = 1 if isinstance(rig.connector, Calling) else 2
            rig.connector.hooks["fetch"] = fail

    rig.connector.hooks["permissions_read"] = write


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("answer", [ItemGone, ItemDenied, ItemTooLarge, ConnectorError])
async def test_what_the_second_fetch_answers(
    rig: Rig, handler: str, answer: type[Exception]
) -> None:
    rig.add("a", SECRET, "g", "x")
    await rig.sync()
    rig.backend.change("a", b"new")
    open_to(rig, "a", "g", "h")
    written_after_the_read(rig, "a", answer)
    await run(rig, handler)
    if answer in (ItemGone, ItemDenied):
        assert await seen(rig) == ""
    else:
        assert await seen(rig) == "g"
        assert await text_of(rig, "a") == SECRET
    rig.connector.hooks.clear()
    await rig.reconcile()
    assert await seen(rig) == "gh"
    assert await text_of(rig, "a") == CLEAN


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("later", ["edit", "deletion"])
async def test_an_unconfirmed_item_that_changes_again_in_the_same_run(
    rig: Rig, handler: str, later: str
) -> None:
    """Mutation: the later entries of an unconfirmed item left out."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    written_after_the_read(rig, "a", ConnectorError)
    if later == "deletion":
        rig.backend.delete("a")
        rig.connector.hooks.clear()
        await run(rig, handler)
        assert await seen(rig) == ""
    else:
        rig.backend.change("a", b"three")
        await run(rig, handler)
        rig.connector.hooks.clear()
        await rig.sync()
        assert await seen(rig) == "g"
        assert await text_of(rig, "a") == rig.backend.items["a"].content


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_new_item_that_is_written_at_every_read(rig: Rig, handler: str) -> None:
    """It is not there until the source is quiet."""
    writes = 0

    async def write(external_id: str) -> None:
        nonlocal writes
        writes += 1
        rig.backend.change(external_id, b"write %d" % writes)

    rig.add("a", b"first", "g")
    rig.connector.hooks["permissions_read"] = write
    for _ in range(2):
        await run(rig, handler)
        found = await rig.rows(
            "SELECT id FROM assets WHERE source_id = %s AND external_id = 'a'", rig.source_id
        )
        assert not found or await seen(rig) == ""
    rig.connector.hooks.clear()
    await rig.reconcile()
    assert await seen(rig) == "g"
    assert await text_of(rig, "a") == rig.backend.items["a"].content


@pytest.mark.parametrize("how", ["no yes", "failed answer"])
@pytest.mark.parametrize("rights", [("g", "h"), ("public",)], ids=["more", "public"])
async def test_skipped_items_whose_first_fetch_is_not_confirmed(
    rig: Rig, how: str, rights: tuple[str, ...]
) -> None:
    """Items skipped for a limit that was raised since, with an event of the same revision: where
    the question gets no yes, the next reconcile stores them."""
    names = ("a", "b", "c")
    for name in names:
        rig.add(name, SECRET + name.encode(), "g")
        rig.connector.fail_fetch[name] = ItemTooLarge("synthetic")
    await rig.sync()
    rig.connector.fail_fetch.clear()
    for name in names:
        granted = [r if r == "public" else rig.principal(r) for r in rights]
        rig.backend.set_permissions(name, granted)
        rig.backend.change(name, rig.backend.items[name].content)

    async def unanswered(*args: Any) -> None:
        raise ConnectorError("synthetic")

    writes = 0

    async def moved(external_id: str) -> None:
        nonlocal writes
        writes += 1
        rig.backend.change(external_id, b"write %d" % writes)

    if how == "no yes":
        rig.connector.hooks["permissions_read"] = moved
    elif isinstance(rig.connector, Calling):
        rig.connector.fail_gives = ConnectorError("synthetic")
    else:  # without the call the question is the second fetch of the item

        async def second(external_id: str) -> None:
            rig.connector.fail_fetch[external_id] = ConnectorError("synthetic")

        rig.connector.hooks["permissions_read"] = second
    await rig.sync()  # the events of the same revisions
    for name in names:  # no text is stored: there is nothing of it to see
        assert [row[1] for row in await rig.revisions(name)] == ["skipped"]
    rig.connector.hooks.clear()
    rig.connector.fail_fetch.clear()
    if isinstance(rig.connector, Calling):
        rig.connector.fail_gives = None
    await rig.reconcile()
    for name in names:
        assert await rig.sees(name, "h")
        assert await text_of(rig, name) == rig.backend.items[name].content
