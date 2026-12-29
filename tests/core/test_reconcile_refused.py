"""What only a ``reconcile`` does when the content store refuses writes (``docs/work/M12-95.md``
criteria 1, 2, 4, 6 and 8): items that are only checked again, items that the job has read already,
and other work between its reads and its writes. What it shares with a ``sync`` is in
``test_store_refuses``.

Real PostgreSQL through the real handlers, the fake connector and store. Synthetic data only.
Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest

from brain.core.catalog import evidence, purge
from brain.core.connector_api import ConnectorError, Discovery
from brain.core.content_store import ContentStoreUnavailable
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check, state_of
from tests.core.limit_support import ALL, ONLY_H, change, is_current, last_run, log, pass_note
from tests.core.lost_content_support import LOSSES, there
from tests.core.retired_support import A1, B1, B2, LOOSE, NEW, HoldRig, hold_rig
from tests.core.store_refusal_support import Refusing, Tries, grant, principals, queued
from tests.core.test_reconcile_denied import make_denied
from tests.core.test_reconcile_unconfirmed import kept_part, make_failed, make_stale
from tests.core.test_store_refuses import with_many

pytestmark = pytest.mark.anyio

Act = Callable[[HoldRig, str], Awaitable[None]]


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


@pytest.fixture
def store(hold: HoldRig) -> Refusing:
    return Refusing(hold.rig.store)


@pytest.fixture
def tries(hold: HoldRig) -> Tries:
    return Tries(hold, "reconcile")


# --- criterion 1: items that are only checked again -----------------------------------------------

AGAIN: dict[str, Act] = {"stale": make_stale, "failed": make_failed, "denied": make_denied}


@pytest.mark.parametrize("name", AGAIN)
async def test_the_run_succeeds_when_only_such_items_were_refused(
    hold: HoldRig, store: Refusing, tries: Tries, name: str
) -> None:
    """Red on main. Mutation: the store's error raised for them."""
    await AGAIN[name](hold, B1)
    before = await kept_part(hold, B1)
    coverage = await state_of(hold.rig, B1)
    hold.quietly(lambda: grant(hold, A1), lambda: hold.rig.backend.delete(LOOSE))
    store.everything = True

    counts = await tries.succeeds()

    assert (counts["unconfirmed"], counts["deleted"]) == (1, 1)
    assert "not_stored" not in counts
    assert await kept_part(hold, B1) == before
    assert await state_of(hold.rig, B1) == coverage
    assert await hold.seen_by(A1) == []
    assert await hold.deleted(LOOSE)
    assert sorted(await queued(hold)) == ["extract", "notify"]
    store.accept()
    await Tries(hold, "reconcile").succeeds()
    assert await is_current(hold, B1)
    assert await hold.seen_by(B1) == ALL


async def test_a_new_revision_fails_the_run_beside_an_item_that_is_checked_again(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    await make_stale(hold, B1)
    hold.quietly(lambda: hold.edit(B2))
    note = await pass_note(hold)
    store.everything = True
    counts = await tries.fails()
    assert (counts["unconfirmed"], counts["not_stored"]) == (1, 1)
    assert await pass_note(hold) == note


async def test_a_new_listing_of_an_item_whose_revision_failed_waits_for_its_content(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """The current revision is ``failed``: it is written, not only checked again."""
    hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    hold.edit(B1)
    await hold.rig.sync()
    hold.connector.fail_fetch.clear()
    assert (await hold.rig.current_revision(B1))[1] == "failed"
    before = await kept_part(hold, B1)
    store.everything = True
    counts = await tries.fails()
    assert counts["not_stored"] == 1
    assert await kept_part(hold, B1) == before


# --- criterion 2: redacted and opened -------------------------------------------------------------


def listed_at(hold: HoldRig, item: str, revision: str) -> None:
    """The listing names ``revision``, whatever the source holds by the time of the fetch."""

    def edit(found: Discovery) -> Discovery:
        items = [
            dataclasses.replace(i, ref=dataclasses.replace(i.ref, source_revision=revision))
            if i.ref.external_id == item
            else i
            for i in found.items
        ]
        return Discovery(found.collections, items)

    hold.connector.edit_discovery = edit


def redact_and_open(hold: HoldRig, item: str) -> None:
    """New content, for ``h`` besides ``g``, while the listing still names the stored revision."""
    held = hold.rig.backend.items[item]
    listed_at(hold, item, revision_of(held.content))
    held.content = b"redacted"
    held.principals = principals(hold, "g", "h")


CHECKED: dict[str, Act] = {
    "stale": make_stale,
    "failed": make_failed,
    **{f"lost ({name})": act for name, act in LOSSES.items()},
}


@pytest.mark.parametrize("name", CHECKED)
async def test_who_is_new_does_not_see_the_old_text_of_an_item_that_is_checked_again(
    hold: HoldRig, store: Refusing, name: str
) -> None:
    """Red on main for the lost item. Mutation: the read recorded as it is for such an item."""
    await CHECKED[name](hold, B1)
    redact_and_open(hold, B1)
    store.everything = True
    for _ in range(3):
        counts = await Tries(hold, "reconcile").succeeds()
        assert counts["unconfirmed"] == 1
        assert not await hold.rig.sees(B1, "h")
        assert await hold.rig.sees(B1, "g")
    store.accept()
    await Tries(hold, "reconcile").succeeds()
    assert await is_current(hold, B1)
    assert await hold.rig.sees(B1, "h")


async def paused(
    hold: HoldRig,
    tries: Tries,
    hook: str,
    between: Callable[[], Awaitable[None]],
    *,
    error: type[Exception] | None = None,
) -> dict[str, Any]:
    """The next attempt, stopped at the first call of ``hook`` while ``between`` runs."""

    async def stop(external_id: str) -> None:
        del hold.connector.hooks[hook]
        await between()

    hold.connector.hooks[hook] = stop
    if error is None:
        return await tries.succeeds()
    return await tries.fails(error)


@pytest.mark.parametrize("name", CHECKED)
async def test_a_sync_that_stores_the_old_text_meanwhile_does_not_open_it(
    hold: HoldRig, store: Refusing, tries: Tries, name: str
) -> None:
    """The item is ``skipped_concurrent``, and its permissions were read after the sync wrote.
    Mutation: the read recorded as it is there."""
    await only_this(hold, B1)
    await CHECKED[name](hold, B1)
    old = hold.rig.backend.items[B1].content
    redact_and_open(hold, B1)
    store.contents = {b"redacted"}
    held = hold.rig.backend.items[B1]

    async def between() -> None:
        held.content, held.principals = old, principals(hold, "g")
        await hold.report(change(hold, B1, "meanwhile"))
        held.content, held.principals = b"redacted", principals(hold, "g", "h")
        hold.connector.edit_discovery = None  # the next listing names what the source holds

    counts = await paused(hold, tries, "permissions", between)

    assert counts["skipped_concurrent"] == 1
    assert await hold.rig.current_revision(B1) == (revision_of(old), "fetched")
    assert not await hold.rig.sees(B1, "h")
    assert await hold.rig.sees(B1, "g")
    for _ in range(5):
        grant(hold, B1, "g", "h")
        await Tries(hold, "sync").fails()
        await Tries(hold, "reconcile").fails()
        assert not await hold.rig.sees(B1, "h")


async def only_this(hold: HoldRig, item: str) -> None:
    """Every other item of the source goes, so that ``item`` is the first that is read."""
    for other in list(hold.rig.backend.items):
        if other != item:
            hold.rig.backend.delete(other)
    await hold.rig.sync()


# --- criterion 4: a lost item behind the refused one ----------------------------------------------


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_lost_item_behind_the_refused_one_heals(
    hold: HoldRig, store: Refusing, tries: Tries, loss: str
) -> None:
    await LOSSES[loss](hold, LOOSE)
    hold.quietly(lambda: hold.edit(A1))
    store.contents = {hold.rig.backend.items[A1].content}
    counts = await tries.fails()
    assert hold.connector.fetched[-2:] == [A1, LOOSE]
    assert (counts["not_stored"], counts["content_lost"], counts["changed"]) == (1, 1, 1)
    assert await there(hold, LOOSE)


# --- criterion 6: what a retry reads again --------------------------------------------------------


async def test_a_retry_reads_only_what_waits_and_what_is_checked_again(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """Mutation: the covered items read again."""
    items = await with_many(hold)
    await make_stale(hold, B1)
    hold.quietly(lambda: hold.edit(items[3]), lambda: hold.add(NEW, "B", "g"))
    store.everything = True
    hold.forget_reads()
    counts = await tries.fails()
    assert sorted(hold.connector.permission_reads) == sorted(set(hold.rig.backend.items) - {NEW})
    assert "kept" not in counts
    others = len(hold.rig.backend.items) - 3
    for _ in range(4):
        hold.forget_reads()
        counts = await tries.fails()
        assert sorted(hold.connector.permission_reads) == sorted([B1, items[3]])
        assert len(hold.connector.fetched) == 3
        assert counts["kept"] == others


async def test_an_attempt_without_a_refusal_reads_the_covered_items(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    hold.quietly(lambda: hold.edit(B1))
    store.everything = True
    await tries.fails()
    store.accept()
    hold.forget_reads()
    counts = await tries.succeeds()
    # B1's content is fetched, so its permissions are read twice (M12-104)
    assert sorted(hold.connector.permission_reads) == sorted([*hold.rig.backend.items, B1])
    assert "kept" not in counts


async def test_a_run_whose_refused_items_are_only_checked_again_reads_the_covered_ones(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    await make_stale(hold, B1)
    hold.quietly(lambda: hold.edit(B2))
    store.everything = True
    await tries.fails()
    store.contents, store.everything = {hold.rig.backend.items[B1].content}, False
    hold.forget_reads()
    counts = await tries.succeeds()
    assert (counts["unconfirmed"], counts.get("kept", 0)) == (1, 0)
    assert sorted(hold.connector.permission_reads) == sorted([*hold.rig.backend.items, B2])


async def test_a_right_withdrawn_between_two_attempts_goes_with_the_next(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """For the item that waits; its evidence is younger than the job. Mutation: it is not read."""
    grant(hold, B1, "g", "h")
    await hold.rig.sync()
    hold.quietly(lambda: hold.edit(B1))
    store.everything = True
    await tries.fails()
    assert await hold.seen_by(B1) == ALL
    hold.rig.backend.items[B1].principals = principals(hold, "h")
    await tries.fails()
    assert await hold.seen_by(B1) == ONLY_H


# --- criterion 8: other work between the read and the write ---------------------------------------


async def report(hold: HoldRig, store: Refusing, *changes: Any) -> None:
    """A sync of exactly ``changes``, whose content the store takes."""
    refused, store.contents = store.contents, set()
    await hold.report(*changes)
    store.contents = refused


async def by_a_change(hold: HoldRig, store: Refusing) -> None:
    held = hold.rig.backend.items[B1]
    new, held.content, held.principals = held.content, b"by the sync", principals(hold, "h")
    await report(hold, store, change(hold, B1, "meanwhile"))
    held.content = new


async def by_a_withdrawal(hold: HoldRig, store: Refusing) -> None:
    """The text stays; an entry whose content is not stored takes the right away."""
    hold.rig.backend.items[B1].principals = principals(hold, "h")
    with pytest.raises(ContentStoreUnavailable):
        await hold.report(change(hold, B1, "meanwhile"))


async def by_a_deletion(hold: HoldRig, store: Refusing) -> None:
    await report(hold, store, change(hold, B1, "meanwhile", "deleted"))


async def by_hiding(hold: HoldRig, store: Refusing) -> None:
    asset = (await hold.rig.asset(B1))[0]
    async with await hold.connect() as conn:
        await evidence.record_unreadable(conn, asset, "error", hold.rig.clock())


async def by_a_retirement(hold: HoldRig, store: Refusing) -> None:
    await hold.retire("B")


async def by_a_purge(hold: HoldRig, store: Refusing) -> None:
    await by_a_deletion(hold, store)
    asset = (await hold.rig.asset(B1))[0]
    async with await hold.connect() as conn, conn.transaction():
        cursor = await conn.execute("SELECT now()")
        row = await cursor.fetchone()
        assert row is not None
        await purge.purge_items(conn, await purge.still_due(conn, [asset], row[0]))


MEANWHILE = {
    "a change": (by_a_change, "skipped_concurrent"),
    "a withdrawal": (by_a_withdrawal, "not_stored"),
    "a deletion": (by_a_deletion, "skipped_concurrent"),
    "hidden": (by_hiding, "left_hidden"),
    "a retirement": (by_a_retirement, "retired"),
    "a purge": (by_a_purge, "skipped_concurrent"),
}


@pytest.mark.parametrize("again", [False, True], ids=["waiting", "checked again"])
@pytest.mark.parametrize("read", ["narrower", "wider"])
@pytest.mark.parametrize("name", MEANWHILE)
async def test_no_older_grant_comes_back(
    hold: HoldRig, store: Refusing, tries: Tries, name: str, read: str, again: bool
) -> None:
    """The reconcile has read ``g`` before the other work takes it away. The run ends with the
    store's error also when nothing waits any more, and its next attempt succeeds."""
    act, counted = MEANWHILE[name]
    await only_this(hold, B1)
    if read == "narrower":
        grant(hold, B1, "g", "h")
        await hold.rig.sync()
    if again:
        await make_stale(hold, B1)
    else:
        hold.quietly(lambda: hold.edit(B1))
    hold.rig.backend.items[B1].principals = principals(hold, "g")
    if read == "wider":
        hold.rig.backend.items[B1].principals = principals(hold, "g", "h")
    store.contents = {hold.rig.backend.items[B1].content}

    async def between() -> None:
        await act(hold, store)

    fails = not again
    counts = await paused(
        hold, tries, "permissions_read", between, error=ContentStoreUnavailable if fails else None
    )

    assert counts["unconfirmed" if again and name == "a withdrawal" else counted] == 1
    assert counts.get("not_stored", 0) == fails
    # the sync's own read lacks ``g`` and names ``h``, who was new to an item for ``g`` alone
    hides = name == "hidden" or (name == "a withdrawal" and read == "wider")
    assert counts.get("left_hidden", 0) == hides
    assert not await hold.rig.sees(B1, "g")
    if name in ("a deletion", "a purge"):
        assert await hold.deleted(B1)
    if name == "a retirement":
        await hold.reinstate("B")
        return
    store.accept()
    if fails:
        await tries.succeeds()
        assert await hold.rig.sees(B1, "g") is (name in ("hidden", "a deletion", "a purge"))
        await check(hold.rig)


async def test_an_earlier_attempt_wrote_the_item_and_it_is_refused_now(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """The item waits under a key that is logged: nobody new sees what the first attempt stored."""
    hold.quietly(lambda: hold.edit(B1), lambda: hold.edit(B2))
    store.contents = {hold.rig.backend.items[B2].content}
    await tries.fails()
    assert await is_current(hold, B1)
    logged = await log(hold, B1)
    hold.quietly(lambda: hold.edit(B1, "redacted"))
    hold.rig.backend.items[B1].principals = principals(hold, "g", "h", "k")
    store.everything = True
    await tries.fails()
    assert not await hold.rig.sees(B1, "h")
    assert await hold.rig.sees(B1, "g")
    assert await log(hold, B1) == logged
    store.accept()
    await tries.attempt()
    assert (await last_run(hold))[0] == "succeeded"
    assert not await hold.rig.sees(B1, "h")  # the key is logged: hidden until the next reconcile
    await Tries(hold, "reconcile").succeeds()
    assert await is_current(hold, B1)
    assert await hold.rig.sees(B1, "h")
