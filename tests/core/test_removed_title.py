"""A title removed at the source is removed from the catalog (``docs/work/M12-23.md``).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store
(the rig of ``retired_support``). Synthetic data only. Visibility is asked of ``brain.permissions``.
The mutation each test turns red on is in its docstring.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import partial
from typing import Any

import pytest

from brain.core import ingest_apply
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import (
    CheckedConnector,
    ConnectorError,
    FetchedItem,
    ItemDenied,
    ItemTooLarge,
    Principal,
)
from brain.core.item_reads import Content
from brain.core.item_writes import title_of
from tests.core.coverage_support import state_of
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch,
    change,
    last_run,
    limited_reconcile,
    log,
    run_reconcile,
    run_sync,
)
from tests.core.retired_support import B1, B2, Callless, HoldRig, hold_rig
from tests.core.test_reconcile_unconfirmed import R0, STALE, make_stale, with_history

pytestmark = pytest.mark.anyio

OLD, NEW_TITLE = "OLD-TITLE-CANARY", "another title"
NEW = "new-LIVE-CANARY-9"
FAILURES: dict[str, Exception] = {
    "failed": ConnectorError("no answer"),
    "denied": ItemDenied("denied"),
    "too large": ItemTooLarge("too large"),
}


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    """The rig; ``B1``, seen by ``g``, has the title ``OLD``."""
    # without the call each item is written before the next is read, so a limit at a later one
    # leaves the earlier one written (M12-100 decision 8)
    async with hold_rig(engine_url, Callless) as made:
        titled(made, B1, OLD)
        made.edit(B1, "titled")
        await made.rig.sync()
        assert await title(made, B1) == OLD
        made.forget_reads()
        yield made


def titled(hold: HoldRig, item: str, text: str) -> None:
    """``fetch`` of ``item`` gives the title ``text``."""

    def edit(found: FetchedItem) -> FetchedItem:
        return dataclasses.replace(found, title=text) if found.ref.external_id == item else found

    hold.connector.edit_fetched = edit


async def title(hold: HoldRig, item: str) -> str | None:
    """The stored title, as it is in the column."""
    found = await hold.rig.one(
        "SELECT title, 1 FROM assets WHERE source_id = %s AND external_id = %s",
        hold.rig.source_id,
        item,
    )
    stored: str | None = found[0]
    return stored


async def store_title(hold: HoldRig, item: str, text: str) -> None:
    await hold.rig.rows(
        "UPDATE assets SET title = %s WHERE source_id = %s AND external_id = %s",
        text,
        hold.rig.source_id,
        item,
    )


def open_to_h(hold: HoldRig, item: str) -> None:
    hold.rig.backend.items[item].principals = (hold.rig.principal("h"),)


# --- criterion 7: the rule ------------------------------------------------------------------------


@pytest.mark.parametrize("reported", [None, "", "reported"])
def test_the_title_of_a_change(reported: str | None) -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    for given in ("", "fetched"):
        content = Content("r", "p", given, "https://example.invalid/p", "t/x", None, now, "0" * 64)
        assert title_of(content, reported) == given
    assert title_of(None, reported) == reported


# --- criterion 1: sync ----------------------------------------------------------------------------


@pytest.mark.parametrize("reported", [None, OLD], ids=["names no title", "names the old one"])
@pytest.mark.parametrize("revision", ["new", "same"])
async def test_a_sync_removes_the_title(hold: HoldRig, revision: str, reported: str | None) -> None:
    """Mutations: fall back to the change's title; keep ``coalesce``; store an empty text."""
    if revision == "new":
        hold.quietly(partial(hold.edit, B1, "second"))
    titled(hold, B1, "")
    open_to_h(hold, B1)
    await run_sync(hold, batch(change(hold, B1, "removed", title=reported)))
    assert (await log(hold, B1))[-1] == ("changed", "removed")
    assert await hold.seen_by(B1) == ONLY_H
    assert await title(hold, B1) is None


# --- criterion 2: reconcile -----------------------------------------------------------------------


@pytest.mark.parametrize("why", ["a new revision", "no listed revision", "confirmed again"])
async def test_a_reconcile_removes_the_title(hold: HoldRig, why: str) -> None:
    """Mutations: an empty fetched title as nothing said; keep ``coalesce``."""
    if why == "a new revision":
        hold.quietly(partial(hold.edit, B1, "second"))
    elif why == "no listed revision":
        hold.connector.without_revision.add(B1)
    else:
        await make_stale(hold, B1)
    assert await title(hold, B1) == OLD
    titled(hold, B1, "")
    open_to_h(hold, B1)
    await hold.rig.reconcile()
    assert await state_of(hold.rig, B1) == ("indexed", None)
    assert await hold.seen_by(B1) == ONLY_H
    assert await title(hold, B1) is None


# --- criterion 3: what keeps it -------------------------------------------------------------------


@pytest.mark.parametrize("reported", [None, NEW_TITLE, ""])
@pytest.mark.parametrize("why", list(FAILURES))
async def test_without_content_the_change_says_what_the_title_is(
    hold: HoldRig, why: str, reported: str | None
) -> None:
    """The revision moves and the item keeps no text, so where the change names no title none stays
    (``docs/work/M12-118.md`` decision 8). Mutations: the old title kept beside the new revision;
    an empty reported title as nothing said."""
    hold.quietly(partial(hold.edit, B1, "second"))
    hold.connector.fail_fetch[B1] = FAILURES[why]
    await run_sync(hold, batch(change(hold, B1, "no content", title=reported)))
    assert (await log(hold, B1))[-1] == ("changed", "no content")
    assert await title(hold, B1) == (reported or None)


@pytest.mark.parametrize("why", list(FAILURES))
async def test_a_reconcile_without_content_keeps_no_title_of_another_revision(
    hold: HoldRig, why: str
) -> None:
    """``docs/work/M12-118.md`` decision 8. Mutation: keep ``coalesce``."""
    hold.quietly(partial(hold.edit, B1, "second"))
    hold.connector.fail_fetch[B1] = FAILURES[why]
    await hold.rig.reconcile()
    assert (await log(hold, B1))[-1][0] == "changed"
    assert await title(hold, B1) is None


async def test_an_item_that_stays_unconfirmed_keeps_its_title(hold: HoldRig) -> None:
    await with_history(hold, B1)
    await make_stale(hold, B1)
    hold.connector.lagging[B1] = R0  # an older revision, without a title
    titled(hold, B1, "")
    await hold.rig.reconcile()
    assert (await hold.counts())["unconfirmed"] == 1
    assert await state_of(hold.rig, B1) == STALE
    assert await title(hold, B1) == OLD


async def test_an_empty_text_already_stored_becomes_null_at_the_next_write(hold: HoldRig) -> None:
    await store_title(hold, B1, "")
    hold.quietly(partial(hold.edit, B1, "second"))
    hold.connector.fail_fetch[B1] = FAILURES["failed"]  # nothing is said about the title
    await run_sync(hold, batch(change(hold, B1, "no content")))
    assert await title(hold, B1) is None


# --- criterion 4: new assets ----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["sync", "reconcile"])
@pytest.mark.parametrize("reported", [None, "", OLD])
async def test_a_new_item_fetched_without_a_title_has_none(
    hold: HoldRig, how: str, reported: str | None
) -> None:
    """Mutations: fall back to the change's title; store an empty text."""
    hold.quietly(partial(hold.add, NEW, "B", "g"))
    titled(hold, NEW, "")
    if how == "sync":
        await run_sync(hold, batch(change(hold, NEW, "new", "added", title=reported)))
    else:
        await hold.rig.reconcile()
    assert await hold.seen_by(NEW) == ALL
    assert await title(hold, NEW) is None


@pytest.mark.parametrize("reported", [None, "", NEW_TITLE])
@pytest.mark.parametrize("why", list(FAILURES))
async def test_a_new_item_without_content_has_the_reported_title(
    hold: HoldRig, why: str, reported: str | None
) -> None:
    """Mutation: store an empty text."""
    hold.quietly(partial(hold.add, NEW, "B", "g"))
    hold.connector.fail_fetch[NEW] = FAILURES[why]
    await run_sync(hold, batch(change(hold, NEW, "new", "added", title=reported)))
    assert (await log(hold, NEW)) == [("added", "new")]
    assert await title(hold, NEW) == (reported or None)


def refuse_the_write(hold: HoldRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The evidence of every read is one the catalog refuses, so the item's write rolls back."""
    real = CheckedConnector.permissions

    async def forged(self: CheckedConnector, *args: Any) -> Any:
        found = await real(self, *args)
        object.__setattr__(found, "principals", frozenset({Principal("service:name/x")}))
        return found

    monkeypatch.setattr(CheckedConnector, "permissions", forged)


@pytest.mark.parametrize("reported", [None, "", OLD])
@pytest.mark.parametrize("fetched", ["", NEW_TITLE, None])
async def test_the_failure_record_of_a_new_item_has_only_the_title_of_the_fetch(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch, fetched: str | None, reported: str | None
) -> None:
    """``fetched`` is ``None``: no content, so the change's title. Mutations: the failure record
    takes the change's title; it stores an empty text."""
    hold.quietly(partial(hold.add, NEW, "B", "g"))
    if fetched is None:
        # after a fetch that failed no read is recorded that the catalog could refuse (M12-118)
        hold.connector.fail_fetch[NEW] = FAILURES["failed"]

        async def refused(*_: Any, **__: Any) -> None:
            raise InvalidInput("injected in the evidence write")

        monkeypatch.setattr(ingest_apply, "record_confirmed", refused)
    else:
        titled(hold, NEW, fetched)
        refuse_the_write(hold, monkeypatch)
    await run_sync(hold, batch(change(hold, NEW, "new", "added", title=reported)))
    assert await log(hold, NEW) == [("failed", "new")]
    assert await hold.seen_by(NEW) == []
    assert await title(hold, NEW) == ((reported if fetched is None else fetched) or None)


@pytest.mark.parametrize("fetched", ["", OLD])
async def test_the_failure_record_of_a_reconcile_has_no_title(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch, fetched: str
) -> None:
    hold.quietly(partial(hold.add, NEW, "B", "g"))
    titled(hold, NEW, fetched)
    refuse_the_write(hold, monkeypatch)
    await hold.rig.reconcile()
    assert [kind for kind, _ in await log(hold, NEW)] == ["failed"]
    assert await title(hold, NEW) is None


# --- criterion 5: the retry of a reconcile --------------------------------------------------------


async def first_attempt(hold: HoldRig) -> None:
    """``B1`` is written as ``changed``; then the limit is met at ``B2``, whose evidence is newer,
    so that it is read later (M05-22)."""
    hold.edit(B2)
    await hold.rig.sync()
    limit = SourceLimit(hold)
    hold.connector.without_revision.add(B1)
    limit.reset(("fetch", B2), ("permissions", B2))
    await limited_reconcile(hold, "r1")
    assert (await log(hold, B1))[-1][1].endswith(":changed")
    limit.reset()


async def retry(hold: HoldRig) -> None:
    open_to_h(hold, B1)
    await run_reconcile(hold, "r1", 2)
    assert (await last_run(hold))[0] == "succeeded"


async def test_a_retry_hides_an_item_whose_title_was_removed_until_the_next_reconcile(
    hold: HoldRig,
) -> None:
    """Mutation: an empty title is no difference in the replay."""
    await first_attempt(hold)
    titled(hold, B1, "")
    await retry(hold)
    assert await title(hold, B1) == OLD  # the key is a replay: the catalog is unchanged
    assert await hold.seen_by(B1) == []

    await run_reconcile(hold, "r2")
    assert await title(hold, B1) is None
    assert await hold.seen_by(B1) == ONLY_H


@pytest.mark.parametrize("stored", ["NULL", "an empty text"])
async def test_a_retry_of_an_item_that_had_no_title_records_the_new_evidence(
    hold: HoldRig, stored: str
) -> None:
    """Mutation: a difference between an empty title and ``NULL``, or an empty text."""
    titled(hold, B1, "")
    await first_attempt(hold)
    assert await title(hold, B1) is None
    if stored == "an empty text":
        await store_title(hold, B1, "")
    await retry(hold)
    assert await hold.seen_by(B1) == ONLY_H


@pytest.mark.parametrize("stored", ["NULL", "an empty text"])
async def test_a_retry_hides_an_item_that_got_a_title_since(hold: HoldRig, stored: str) -> None:
    titled(hold, B1, "")
    await first_attempt(hold)
    if stored == "an empty text":
        await store_title(hold, B1, "")
    titled(hold, B1, NEW_TITLE)
    await retry(hold)
    assert await hold.seen_by(B1) == []
    await run_reconcile(hold, "r2")
    assert await title(hold, B1) == NEW_TITLE
    assert await hold.seen_by(B1) == ONLY_H


# --- criterion 8: deletions and restores ----------------------------------------------------------


@pytest.mark.parametrize("fetched", ["", NEW_TITLE])
@pytest.mark.parametrize("how", ["sync", "reconcile"])
async def test_a_deletion_keeps_the_title_and_a_restore_stores_the_fetched_one(
    hold: HoldRig, how: str, fetched: str
) -> None:
    async def run() -> None:
        await (hold.rig.sync() if how == "sync" else hold.rig.reconcile())

    titled(hold, B1, fetched)
    hold.rig.backend.delete(B1)
    await run()
    assert await hold.deleted(B1)
    assert await title(hold, B1) == OLD

    hold.add(B1, "B", "h")
    await run()
    assert (await log(hold, B1))[-1][0] == "restored"
    assert await hold.seen_by(B1) == ONLY_H
    assert await title(hold, B1) == (fetched or None)
