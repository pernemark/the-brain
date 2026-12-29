"""A reconcile fetches an item again while its coverage says its content is not confirmed
(``docs/work/M12-22.md``).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store.
Synthetic data only. Visibility is asked of ``brain.permissions``. An item is *kept* when its change
log, revisions, path, current revision and coverage row (``updated_at`` included) are the same
before and after, and its evidence is the new read. The mutation each test turns red on is in its
docstring.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal
from uuid import uuid4

import pytest

from brain.core import coverage_policy
from brain.core.catalog.snapshot import AssetState, source_state
from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    DiscoveredItem,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
)
from brain.core.reconcile_calc import needs_ingest, unconfirmed
from brain.permissions import revision_facts
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check, state_of
from tests.core.engine_support import reconcile_between
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    last_run,
    limited_reconcile,
    log,
    run_reconcile,
)
from tests.core.retired_support import (
    A1,
    A2_PUBLIC,
    B1,
    B2,
    FRESHNESS,
    LOOSE,
    HoldRig,
    hold_rig,
)
from tests.core.text_support import Scripted
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio

INDEXED = ("indexed", None)
STALE = ("stale", "newer_revision")
FAILED = ("failed", "ConnectorError")
R0, R1, R3 = b"r0 of the item", b"r1 of the item", b"r3 of the item"


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


# --- the two states -------------------------------------------------------------------------------


async def make_stale(hold: HoldRig, item: str) -> None:
    """The change feed reported a newer revision and ``fetch`` gave the stored one; now the listing
    and ``fetch`` both give the stored one."""
    held = hold.rig.backend.items[item]
    stored = held.content
    hold.connector.lagging[item] = stored
    hold.edit(item, f"newer {uuid4()}")
    await hold.rig.sync()
    del hold.connector.lagging[item]
    held.content = stored
    assert await state_of(hold.rig, item) == STALE


async def make_failed(hold: HoldRig, item: str) -> None:
    """A change named the stored revision at its path and its ``fetch`` failed once. A rename
    would not do: nothing of one that brought no content is written (M12-100, amendment 7)."""
    hold.rig.backend.change(item, hold.rig.backend.items[item].content)
    hold.connector.fail_fetch[item] = ConnectorError("a passing error")
    await hold.rig.sync()
    del hold.connector.fail_fetch[item]
    assert await state_of(hold.rig, item) == FAILED


STATES = {"stale": make_stale, "failed": make_failed}


async def with_history(hold: HoldRig, item: str) -> None:
    """``item`` holds r0 and then r1, which is current."""
    for content in (R0, R1):
        hold.rig.backend.change(item, content)
        await hold.rig.sync()
    assert await hold.rig.current_revision(item) == (revision_of(R1), "fetched")


async def newer_at_source(hold: HoldRig, item: str) -> bool:
    """The warning ``stale`` a reader that sees the item gets."""
    asset_id = (await hold.rig.asset(item))[0]
    bob = hold.subjects[1]
    async with await hold.connect() as conn:
        facts = await revision_facts.current(
            conn,
            bob,
            scope(hold.rig.source_id, principals=bob),
            [asset_id],
            freshness=FRESHNESS,
        )
    return facts[asset_id].newer_at_source


async def kept_part(hold: HoldRig, item: str) -> tuple[Any, ...]:
    tables = ("asset_changes", "asset_revisions", "coverage_items")
    return await hold.contents([item], tables), (await hold.rig.asset(item))[:4]


def only_h(hold: HoldRig, item: str) -> None:
    """The source takes the item from ``g`` and gives it to ``h``."""
    hold.rig.backend.items[item].principals = (hold.rig.principal("h"),)


def record_order(hold: HoldRig, item: str) -> list[str]:
    """The reads of ``item``, in order."""
    order: list[str] = []

    def hook(method: str) -> Any:
        async def call(external_id: str) -> None:
            if external_id == item:
                order.append(method)

        return call

    for method in ("fetch", "permissions"):
        hold.connector.hooks[method] = hook(method)
    return order


# --- criterion 1: the rule ------------------------------------------------------------------------


def state(**changes: Any) -> AssetState:
    base: dict[str, Any] = {
        "id": uuid4(),
        "external_id": "doc",
        "deleted_at": None,
        "current_revision_id": uuid4(),
        "changes": 1,
        "revision_status": "fetched",
        "revision_source": "r1",
        "last_change": "changed",
        "path": "docs/doc.txt",
        "collection": "A",
        "coverage": "stale",
        "evidence": uuid4(),
    }
    return AssetState(**(base | changes))


def listing(
    status: Literal["available", "skipped"] = "available", revision: str | None = "r1"
) -> DiscoveredItem:
    reason = "excluded" if status == "skipped" else None
    return DiscoveredItem(ItemRef("doc", "docs/doc.txt", revision), "A", status, reason)


@pytest.mark.parametrize("coverage", [None, *coverage_policy.STATES])
def test_only_stale_and_failed_coverage_is_checked_again(coverage: str | None) -> None:
    held = state(coverage=coverage)
    assert unconfirmed(held, listing()) is (coverage in ("stale", "failed"))
    assert not unconfirmed(held, listing("skipped"))
    assert not needs_ingest(held, listing())


@pytest.mark.parametrize("coverage", ["stale", "failed"])
def test_an_item_that_is_written_or_has_no_fetched_content_is_not_checked_again(
    coverage: str,
) -> None:
    given = partial(state, coverage=coverage)
    assert not unconfirmed(None, listing())
    assert not needs_ingest(given(revision_status="skipped"), listing())
    # a skipped one is, while the source has something newer (M12-96, amendment 3)
    assert unconfirmed(given(revision_status="skipped"), listing()) is (coverage == "stale")
    assert not unconfirmed(given(revision_status="skipped"), listing("skipped"))
    for taken in (
        given(deleted_at=datetime.now(UTC)),
        given(current_revision_id=None, revision_status=None, revision_source=None),
        given(revision_status="failed"),
        given(last_change="failed"),
        given(revision_source="r2"),
        given(path="docs/other.txt"),
        given(collection="B"),
    ):
        assert needs_ingest(taken, listing())
        assert not unconfirmed(taken, listing())
    assert not unconfirmed(given(), listing(revision=None))


@pytest.mark.parametrize("coverage", [None, *coverage_policy.STATES])
def test_a_denied_revision_is_checked_again_whatever_its_coverage(coverage: str | None) -> None:
    """``docs/work/M12-26.md`` decision 1."""
    given = partial(state, coverage=coverage, revision_status="denied")
    assert unconfirmed(given(), listing())
    assert not needs_ingest(given(), listing())
    assert not unconfirmed(given(), listing("skipped"))
    for taken in (
        given(deleted_at=datetime.now(UTC)),
        given(last_change="failed"),
        given(revision_source="r2"),
        given(path="docs/other.txt"),
        given(collection="B"),
    ):
        assert needs_ingest(taken, listing())
        assert not unconfirmed(taken, listing())
    assert not unconfirmed(given(), listing(revision=None))


async def test_the_snapshot_holds_the_coverage_state(hold: HoldRig) -> None:
    await make_stale(hold, B1)
    async with await hold.connect() as conn:
        found = await source_state(conn, hold.rig.source_id)
        assert (found[B1].coverage, found[B2].coverage) == ("stale", "indexed")
        await conn.execute("DELETE FROM coverage_items WHERE asset_id = %s", (found[B2].id,))
        assert (await source_state(conn, hold.rig.source_id))[B2].coverage is None


# --- criteria 2, 3 and 5: what ends the state -----------------------------------------------------


@pytest.mark.parametrize("name", list(STATES))
@pytest.mark.parametrize("served", [R1, R3], ids=["the stored revision", "one never held"])
async def test_a_confirmed_or_replaced_item_is_indexed(
    hold: HoldRig, name: str, served: bytes
) -> None:
    """Mutations: ignore coverage; take only ``stale``; skip the evidence."""
    await with_history(hold, B1)
    await STATES[name](hold, B1)
    if served == R3:

        async def moved_on(*_: str) -> None:  # the source moves on after its listing
            hold.rig.backend.items[B1].content = R3

        hold.connector.hooks["discovered"] = moved_on
    changes = await log(hold, B1)
    only_h(hold, B1)
    hold.forget_reads()
    order = record_order(hold, B1)

    await hold.rig.reconcile()
    assert await state_of(hold.rig, B1) == INDEXED
    assert await hold.rig.current_revision(B1) == (revision_of(served), "fetched")
    assert not await newer_at_source(hold, B1)
    after = await log(hold, B1)
    assert after[:-1] == changes
    assert after[-1][0] == "changed"
    assert hold.connector.fetched == [B1]
    assert order == ["fetch", "permissions"]
    assert await hold.seen_by(B1) == ONLY_H
    counts = await hold.counts()
    assert (counts["changed"], counts["fetched"]) == (1, 1)
    assert "unconfirmed" not in counts
    held = hold.rig.backend.items[B1]
    async with await hold.connect() as conn:
        assert (await source_state(conn, hold.rig.source_id))[B1].path == held.path
    await check(hold.rig)

    held.content = served  # the listing caught up
    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == []
    assert await log(hold, B1) == after


# --- criteria 4 and 5: what keeps it --------------------------------------------------------------


class OwnError(ConnectorError):
    """A connector's own error."""


OUTCOMES: dict[str, Exception | bytes] = {
    "denied": ItemDenied("denied"),
    "too large": ItemTooLarge("too large"),
    "contract violation": ContractViolation("violation"),
    "own error": OwnError("own"),
    "an older revision": R0,
}


@pytest.mark.parametrize("name", list(STATES))
@pytest.mark.parametrize("outcome", list(OUTCOMES))
async def test_an_item_the_source_does_not_confirm_is_kept_with_the_new_evidence(
    hold: HoldRig, name: str, outcome: str
) -> None:
    """Mutations: write the outcome of a failed fetch; apply content behind the listing; skip the
    evidence of a kept item.

    What is recorded takes away and gives nobody anything: a ``fetch`` that brought nothing is a
    no, and ``h`` was not let in by any read that was confirmed (M12-100 decisions 4 a, 5 and
    amendment 7)."""
    await with_history(hold, B1)
    await STATES[name](hold, B1)
    served = OUTCOMES[outcome]
    if isinstance(served, bytes):
        hold.connector.lagging[B1] = served
    else:
        hold.connector.fail_fetch[B1] = served
    before, coverage = await kept_part(hold, B1), await state_of(hold.rig, B1)
    only_h(hold, B1)
    order = record_order(hold, B1)
    # A denied text that is held is ``stale`` (amendment 1), and so is one whose content the
    # source no longer gives (decision 5): there the coverage row alone changes.
    turns_stale = name == "failed" and outcome in ("denied", "an older revision")
    if turns_stale:
        coverage = STALE

    def but_coverage(part: tuple[Any, ...]) -> tuple[Any, ...]:
        tables, asset = part
        skip = "coverage_items" if turns_stale else None
        return {name: rows for name, rows in tables.items() if name != skip}, asset

    for run in (1, 2):  # the next reconcile fetches again
        await hold.rig.reconcile()
        assert but_coverage(await kept_part(hold, B1)) == but_coverage(before)
        assert await hold.seen_by(B1) == []
        assert (await hold.rig.current_evidence(B1))[0] == "error"
        # A denied item's permissions are not asked for (amendment 1); content that the source
        # no longer gives is read once more (decision 5).
        each = ["fetch"] if outcome == "denied" else ["fetch", "permissions"]
        assert order == each * (2 if outcome == "an older revision" else 1) * run
        counts = await hold.counts()
        assert counts["unconfirmed"] == 1
        assert not {"changed", "failed", "denied", "skipped", "fetched"} & set(counts)
    assert coverage == await state_of(hold.rig, B1)

    hold.connector.fail_fetch.clear()
    hold.connector.lagging.clear()
    await hold.rig.reconcile()
    assert await state_of(hold.rig, B1) == INDEXED
    assert await hold.seen_by(B1) == ONLY_H


@pytest.mark.parametrize("confirmed", [True, False])
async def test_permissions_the_source_does_not_know_hide_the_item(
    hold: HoldRig, confirmed: bool
) -> None:
    await make_stale(hold, B1)
    if not confirmed:
        hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    hold.rig.backend.unknown.add(B1)
    await hold.rig.reconcile()
    assert await state_of(hold.rig, B1) == (INDEXED if confirmed else STALE)
    assert await hold.seen_by(B1) == []


# --- criterion 6: what can take the item away -----------------------------------------------------


@pytest.mark.parametrize("name", list(STATES))
async def test_an_item_the_new_fetch_finds_gone_is_deleted(hold: HoldRig, name: str) -> None:
    """Mutation: keep the item after ``ItemGone``."""
    await STATES[name](hold, B1)
    hold.connector.fail_fetch[B1] = ItemGone("gone")
    await hold.rig.reconcile()
    assert await hold.deleted(B1)
    assert await hold.seen_by(B1) == []
    assert await state_of(hold.rig, B1) is None
    await check(hold.rig)


@pytest.mark.parametrize("name", list(STATES))
async def test_the_stored_revision_with_other_content_is_a_failure(
    hold: HoldRig, name: str
) -> None:
    await STATES[name](hold, B1)
    current = await hold.rig.current_revision(B1)

    def other(found: FetchedItem) -> FetchedItem:
        return dataclasses.replace(found, content=b"other bytes")

    hold.connector.edit_fetched = other
    await hold.rig.reconcile()
    assert (await log(hold, B1))[-1][0] == "failed"
    assert await state_of(hold.rig, B1) == ("failed", "RevisionConflict")
    assert await hold.rig.current_revision(B1) == current
    assert (await hold.rig.current_evidence(B1))[0] == "error"
    assert await hold.seen_by(B1) == []


# --- criteria 7 and 8: a retired collection, a concurrent sync ------------------------------------


async def test_an_item_of_a_retired_collection_is_not_checked(hold: HoldRig) -> None:
    """Mutation: fetch before the hold is asked."""
    await make_stale(hold, A1)
    await make_stale(hold, B1)
    await hold.retire("A")
    hold.relist(B1, "A")  # stored in B, now named under A
    before, named = await hold.contents([A1]), await kept_part(hold, B1)
    hold.forget_reads()
    await hold.rig.reconcile()
    assert not {A1, B1} & set(hold.reads())
    assert await hold.contents([A1]) == before
    assert await kept_part(hold, B1) == named
    assert await hold.seen_by(B1) == []

    await hold.reinstate("A")
    await hold.rig.reconcile()
    assert {A1, B1} <= set(hold.connector.fetched)
    for item in (A1, B1):
        assert await state_of(hold.rig, item) == INDEXED
        assert await hold.seen_by(item) == ALL


@pytest.mark.parametrize("confirmed", [True, False])
async def test_a_sync_between_the_snapshot_and_the_write_wins(
    hold: HoldRig, confirmed: bool
) -> None:
    await make_stale(hold, B1)
    if not confirmed:
        hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    """The read was made for the content of before: of what the sync recorded it only takes away
    (M12-100 decision 7)."""
    left: list[Any] = []

    async def between() -> None:
        hold.connector.fail_fetch.clear()
        hold.edit(B1, "by the sync")
        await hold.rig.sync()
        assert await state_of(hold.rig, B1) == INDEXED
        left.append(await kept_part(hold, B1))
        only_h(hold, B1)

    # B1 is listed first: the pause is at the first call.
    hold.rig.backend.items = {B1: hold.rig.backend.items.pop(B1), **hold.rig.backend.items}
    await reconcile_between(hold.rig, "permissions", between)
    [(status, counts)] = [run[1:] for run in await hold.rig.runs() if run[0] == "reconcile"]
    assert (status, counts["skipped_concurrent"]) == ("succeeded", 1)
    assert "unconfirmed" not in counts
    assert [await kept_part(hold, B1)] == left
    assert await hold.seen_by(B1) == []  # ``h`` was not let in by the sync's read


# --- criterion 9: the retry of the same job -------------------------------------------------------


class Callless(Scripted):
    """Without ``still_gives``: an item is asked for at once and written before the next is read.
    With the call it waits for its group, and a limit at a later item leaves it unwritten (M12-100
    decision 8)."""

    @property
    def still_gives(self) -> Any:
        raise AttributeError("no such call")


@pytest.fixture
async def callless(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Callless) as made:
        yield made


async def first_attempt(hold: HoldRig) -> None:
    """``B1`` is written under the run's key; the attempt then ends at a limit at ``B2``, whose
    evidence is newer, so that it is read later (M05-22)."""
    hold.edit(B2)
    await hold.rig.sync()
    limit = SourceLimit(hold)
    limit.reset(("fetch", B2), ("permissions", B2))
    await limited_reconcile(hold, "r1")
    assert (await log(hold, B1))[-1][1].endswith(":changed")
    limit.reset()


async def retry(hold: HoldRig) -> None:
    await run_reconcile(hold, "r1", 2)
    assert (await last_run(hold))[0] == "succeeded"


async def test_a_retry_leaves_a_confirmed_item_as_it_is(callless: HoldRig) -> None:
    hold = callless
    await make_stale(hold, B1)
    await first_attempt(hold)
    before = await kept_part(hold, B1)
    assert await state_of(hold.rig, B1) == INDEXED
    hold.forget_reads()
    await retry(hold)
    assert hold.connector.fetched == []
    assert await kept_part(hold, B1) == before
    assert await hold.seen_by(B1) == ALL


@pytest.mark.parametrize("served", ["nothing", "a revision never held", "the stored revision"])
async def test_a_retry_after_a_sync_made_the_item_stale_again(
    callless: HoldRig, served: str
) -> None:
    """The key is logged, so the retry changes no catalog row and ends no state. The read is
    recorded only when the new fetch confirms what is stored. Mutation: record the read in a
    retried run whose key is logged."""
    hold = callless
    await make_stale(hold, B1)
    await first_attempt(hold)
    await make_stale(hold, B1)
    only_h(hold, B1)
    before = await kept_part(hold, B1)
    if served == "nothing":
        hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    elif served == "a revision never held":
        hold.connector.lagging[B1] = R3

    await retry(hold)
    assert await kept_part(hold, B1) == before
    assert await state_of(hold.rig, B1) == STALE
    assert await hold.seen_by(B1) == (ONLY_H if served == "the stored revision" else [])

    hold.connector.fail_fetch.clear()
    hold.connector.lagging.clear()
    await run_reconcile(hold, "r2")  # new keys
    assert await state_of(hold.rig, B1) == INDEXED
    assert await hold.seen_by(B1) == ONLY_H


async def test_a_rename_whose_fetch_fails_is_not_written(hold: HoldRig) -> None:
    """Path, title and link of an item that holds text are of one ``fetch`` (M12-100 amendment 7):
    nothing of a rename that brought no content is written, so no key of it is logged."""
    before = await hold.rig.asset(B1)
    hold.quietly(partial(hold.rig.backend.rename, B1, "docs/renamed.txt"))
    hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    for key in ("r1", "r2"):
        await run_reconcile(hold, key)
        assert (await hold.rig.asset(B1))[:4] == before[:4]
        assert await state_of(hold.rig, B1) == STALE
        assert await hold.seen_by(B1) == ALL

    hold.connector.fail_fetch.clear()
    await run_reconcile(hold, "r3")
    assert await state_of(hold.rig, B1) == INDEXED
    assert (await hold.rig.asset(B1))[1] == "docs/renamed.txt"
    assert await hold.seen_by(B1) == ALL


# --- criteria 10 and 11: a rate limit; no extra work ----------------------------------------------


@pytest.mark.parametrize("method", ["fetch", "permissions"])
@pytest.mark.parametrize("name", list(STATES))
async def test_a_rate_limit_leaves_the_item_untouched(
    hold: HoldRig, name: str, method: str
) -> None:
    await STATES[name](hold, B1)
    before = await hold.contents([B1])
    limit = SourceLimit(hold)
    limit.reset((method, B1))
    await limited_reconcile(hold, "r1")
    assert limit.late == []
    assert await hold.contents([B1]) == before
    assert await hold.seen_by(B1) == ALL


async def test_denied_and_skipped_items_are_not_fetched_again(hold: HoldRig) -> None:
    """Items denied or skipped from the start, and ones whose content is held. Only the denied
    ones are fetched (``docs/work/M12-26.md`` decision 1; a held text that was denied is ``stale``,
    M12-100 amendment 1). Mutation: check
    ``skipped`` revisions, or ``denied`` and ``skipped`` coverage, again."""
    new_denied, new_skipped = "denied-LIVE-CANARY-8", "skipped-LIVE-CANARY-9"
    for item in (new_denied, new_skipped):
        hold.add(item, "B", "g")
    for item in (B1, LOOSE):
        hold.rig.backend.change(item, hold.rig.backend.items[item].content)
    for item in (new_denied, B1):
        hold.connector.fail_fetch[item] = ItemDenied("denied")
    for item in (new_skipped, LOOSE):
        hold.connector.fail_fetch[item] = ItemTooLarge("too large")
    await hold.rig.sync()
    hold.connector.fail_fetch.clear()
    states = {item: (await state_of(hold.rig, item) or ("",))[0] for item in hold.rig.backend.items}
    assert states == {
        A1: "indexed", A2_PUBLIC: "indexed", B2: "indexed",
        new_denied: "denied", B1: "stale", new_skipped: "skipped", LOOSE: "skipped",
    }  # fmt: skip
    assert (await hold.rig.current_revision(B1))[1] == "fetched"
    hold.forget_reads()
    await hold.rig.reconcile()
    assert sorted(hold.connector.fetched) == sorted([B1, new_denied])
    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == []
