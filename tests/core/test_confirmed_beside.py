"""A store that refuses the second ``fetch``, other work between the read, the question and the
write, a moved collection, and the two scenes of amendment 2 point 11 (``docs/work/M12-100.md``
criteria 1 and 8), over the real ``sync`` and ``reconcile`` handlers and real PostgreSQL.
SYNTHETIC FIXTURES.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress

import pytest

from brain.core.connector_api import ConnectorError, ItemRef, ItemTooLarge, Source
from brain.core.content_store import ContentStoreUnavailable
from tests.core.confirm_support import CLEAN, SECRET, text_of
from tests.core.engine_support import Rig, reconcile_between
from tests.core.retired_support import B1, B2, Callless, HoldRig, Scripted, hold_rig
from tests.core.store_refusal_support import HANDLERS, Refusing, Tries

pytestmark = pytest.mark.anyio


class Asking(Scripted):
    """With the hook "gives" at the question."""

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        await self._hook("gives")
        return await super().still_gives(source, refs)


@pytest.fixture(params=[Asking, Callless], ids=lambda kind: kind.__name__.lower())
async def hold(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, request.param) as made:
        yield made


async def seen(rig: Rig, ext: str = B1) -> str:
    return "".join([group for group in "gh" if await rig.sees(ext, group)])


def source_gives(hold: HoldRig, item: str, text: bytes, *groups: str) -> None:
    """The source holds ``text`` and gives the item to ``groups``, with no event."""

    def act() -> None:
        hold.rig.backend.change(item, text)
        hold.rig.backend.items[item].principals = tuple(hold.rig.principal(g) for g in groups)

    hold.quietly(act)


def once(hold: HoldRig, hook: str, ext: str, act: Callable[[], None]) -> None:
    async def happen(external_id: str = ext) -> None:
        if external_id == ext:
            del hold.connector.hooks[hook]
            act()

    hold.connector.hooks[hook] = happen


async def never_the_secret_to_h(hold: HoldRig, ext: str = B1) -> None:
    if await hold.rig.sees(ext, "h"):
        assert SECRET not in await text_of(hold.rig, ext)


async def refused_or_not(run: Callable[[], Awaitable[None]]) -> None:
    with suppress(ContentStoreUnavailable):
        await run()


# --- a store that refuses the second fetch ----------------------------------------------------------


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_store_that_refuses_the_second_fetch(hold: HoldRig, handler: str) -> None:
    store = Refusing(hold.rig.store)
    hold.rig.backend.change(B1, SECRET)
    once(hold, "permissions", B1, lambda: source_gives(hold, B1, CLEAN, "g", "h"))
    store.contents = {CLEAN}
    attempts = Tries(hold, handler)
    await attempts.fails()
    assert await seen(hold.rig) == "g"
    await never_the_secret_to_h(hold)
    store.accept()
    await attempts.succeeds()
    await hold.rig.reconcile()
    assert await text_of(hold.rig, B1) == CLEAN
    assert await seen(hold.rig) == "gh"


# --- amendment 2, point 11 ------------------------------------------------------------------------


async def test_a_listed_item_that_is_only_looked_at_again_needs_its_yes(hold: HoldRig) -> None:
    """A rename whose ``fetch`` failed left the item ``stale``; reconcile fetches it again only to
    look. Mutation: the read of a looked-at item recorded as it is."""
    hold.rig.backend.change(B1, SECRET)
    await hold.rig.sync()
    hold.rig.backend.rename(B1, "docs/r.txt")
    hold.connector.fail_fetch[B1] = ConnectorError("synthetic")
    await hold.rig.sync()
    hold.quietly(lambda: hold.rig.backend.rename(B1, f"docs/{B1}.txt"))
    hold.connector.fail_fetch.clear()
    once(hold, "permissions", B1, lambda: source_gives(hold, B1, CLEAN, "g", "h"))
    await hold.rig.reconcile()
    await never_the_secret_to_h(hold)
    await hold.rig.sync()
    await hold.rig.reconcile()
    assert await seen(hold.rig) == "gh"
    assert await text_of(hold.rig, B1) == CLEAN


@pytest.mark.parametrize("handler", HANDLERS)
async def test_wider_rights_do_not_land_on_the_text_of_an_item_that_only_moved(
    hold: HoldRig, handler: str
) -> None:
    """The ``fetch`` of a move brings newer text that the store refuses; the item is at rest for
    the next run, in which the source has opened it."""
    store = Refusing(hold.rig.store)
    hold.rig.backend.change(B1, SECRET)
    await hold.rig.sync()
    hold.rig.backend.rename(B1, "docs/r.txt")
    once(hold, "fetch", B1, lambda: source_gives(hold, B1, CLEAN, "g", "h"))
    store.contents = {CLEAN}
    attempts = Tries(hold, handler)
    await attempts.fails()
    assert await seen(hold.rig) == "g"
    await refused_or_not(hold.rig.reconcile if handler == "sync" else hold.rig.sync)
    await never_the_secret_to_h(hold)
    store.accept()
    await hold.rig.sync()
    await hold.rig.reconcile()
    assert await text_of(hold.rig, B1) == CLEAN
    assert await seen(hold.rig) == "gh"


# --- a batch of three entries ----------------------------------------------------------------------


@pytest.mark.parametrize("later", [False, True], ids=["one refusal", "refused again later"])
async def test_a_failed_move_then_a_refused_store_then_the_item_again(
    hold: HoldRig, later: bool
) -> None:
    """``B1`` is renamed and its ``fetch`` fails while the source cleans and opens it; a change of
    ``B2`` is refused by the store; a change of ``B1`` comes after it in the batch."""
    store = Refusing(hold.rig.store)
    backend = hold.rig.backend
    backend.change(B1, SECRET)
    await hold.rig.sync()
    backend.rename(B1, "docs/r.txt")
    hold.edit(B2, "refused")
    backend.change(B1, CLEAN)
    backend.items[B1].principals = tuple(hold.rig.principal(g) for g in "gh")
    store.contents = {f"refused {B2}".encode()}
    failed = False

    async def fetch(external_id: str) -> None:
        nonlocal failed
        if external_id == B1 and not failed:
            failed = True
            raise ConnectorError("synthetic")

    hold.connector.hooks["fetch"] = fetch
    attempts = Tries(hold, "sync")
    await attempts.fails()
    await never_the_secret_to_h(hold)
    if later:
        hold.edit(B2, "refused again")
        store.contents = {f"refused again {B2}".encode()}
        await attempts.fails()
        await never_the_secret_to_h(hold)
    await refused_or_not(hold.rig.reconcile)
    await never_the_secret_to_h(hold)
    store.accept()
    await attempts.succeeds()
    await hold.rig.reconcile()
    assert await text_of(hold.rig, B1) == CLEAN
    assert await seen(hold.rig) == "gh"


# --- beside other work ----------------------------------------------------------------------------


def acted(hold: HoldRig, act: str) -> None:
    backend = hold.rig.backend
    if act == "edit":
        backend.change(B1, CLEAN)
    elif act == "hide":
        backend.items[B1].principals = (hold.rig.principal("x"),)
        backend.change(B1, CLEAN)
    elif act == "open":
        backend.items[B1].principals = tuple(hold.rig.principal(g) for g in "gh")
        backend.change(B1, CLEAN)
    else:
        backend.delete(B1)


@pytest.mark.parametrize("act", ["edit", "hide", "open", "delete"])
@pytest.mark.parametrize("at", ["permissions_read", "gives"])
async def test_a_sync_between_the_read_the_question_and_the_write(
    engine_url: str, at: str, act: str
) -> None:
    async with hold_rig(engine_url, Asking) as hold:
        hold.rig.backend.change(B1, SECRET)
        await hold.rig.sync()
        source_gives(hold, B1, SECRET, "g", "h")

        async def between() -> None:
            acted(hold, act)
            await hold.rig.sync()

        await reconcile_between(hold.rig, at, between)
        await never_the_secret_to_h(hold)
        if act in ("hide", "delete"):
            assert await seen(hold.rig) == ""
        await hold.rig.reconcile()
        assert await seen(hold.rig) == ("" if act in ("hide", "delete") else "gh")


@pytest.mark.parametrize("at", ["permissions_read", "gives"])
async def test_a_retirement_between_the_read_the_question_and_the_write(
    engine_url: str, at: str
) -> None:
    async with hold_rig(engine_url, Asking) as hold:
        source_gives(hold, B1, CLEAN, "g", "h")

        async def between() -> None:
            await hold.retire("B")

        await reconcile_between(hold.rig, at, between)
        assert await seen(hold.rig) == ""


# --- a collection that moved without content --------------------------------------------------------


@pytest.mark.parametrize("why", ["too large", "not confirmed"])
@pytest.mark.parametrize("retired", ["A", "B"])
async def test_the_collection_is_written_where_the_content_is_not(
    hold: HoldRig, why: str, retired: str
) -> None:
    """``B1`` moves to ``A`` and its content is not there; a retirement of ``A`` hides it at once,
    one of ``B`` does not. Mutation: the collection not written."""
    hold.rig.backend.items[B1].principals = (hold.rig.principal("g"),)
    if why == "too large":
        hold.connector.fail_fetch[B1] = ItemTooLarge("synthetic")
    else:
        hold.connector.lagging[B1] = SECRET
    hold.move(B1, "A")
    await hold.rig.sync()
    assert await hold.stored_in(B1) == await hold.collection_id("A")
    await hold.retire(retired)
    assert await seen(hold.rig) == ("" if retired == "A" else "g")
