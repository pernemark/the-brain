"""A reconcile fetches an item again whose stored content is lost (``docs/work/M12-93.md`` criteria
4 to 6, and the amendments): what the fetch can end as, and which items are left alone.

Real PostgreSQL through the real ``sync``, ``reconcile`` and ``extract`` handlers, the fake
connector and store. Synthetic data only. Visibility is asked of ``brain.permissions``. *Kept* is as
in ``test_reconcile_unconfirmed``. That the item heals is in ``test_reconcile_lost_healed``.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from typing import Any

import pytest

from brain.core import coverage_policy, reconcile
from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    FetchedItem,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    RateLimited,
)
from brain.core.content_store import ContentIntegrityError, ContentStoreUnavailable
from brain.core.reconcile_calc import needs_fetch, needs_ingest, only_lost, unconfirmed
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check, state_of
from tests.core.engine_support import make_job, reconcile_between
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch_size,
    last_run,
    limited_reconcile,
    log,
    run_reconcile,
)
from tests.core.lost_content_support import (
    LOSSES,
    by_a_stall,
    by_the_ledger,
    extract,
    stalled,
    there,
)
from tests.core.retired_support import A1, B1, B2, LOOSE, NEW, Callless, HoldRig, hold_rig
from tests.core.test_reconcile_returning import counted
from tests.core.test_reconcile_unconfirmed import (
    INDEXED,
    STALE,
    first_attempt,
    kept_part,
    listing,
    make_stale,
    only_h,
    record_order,
    retry,
    state,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def callless(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Callless) as made:
        yield made


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


# --- the rule -------------------------------------------------------------------------------------

lost = partial(state, content_lost=True)


@pytest.mark.parametrize("coverage", [None, *coverage_policy.STATES])
def test_lost_content_is_fetched_again_whatever_the_coverage(coverage: str | None) -> None:
    held = lost(coverage=coverage)
    assert unconfirmed(held, listing())
    assert not needs_ingest(held, listing())
    assert only_lost(held, listing()) is (coverage not in ("stale", "failed"))
    assert not needs_fetch(held, listing("skipped"))
    assert not only_lost(state(coverage=coverage), listing())


def test_an_item_that_is_written_or_has_no_fetched_content_is_not_fetched_for_it() -> None:
    given = partial(lost, coverage="indexed")
    assert not only_lost(None, listing())
    assert not needs_fetch(given(revision_status="skipped"), listing())
    assert not only_lost(given(revision_status="denied"), listing())
    for taken in (
        given(deleted_at=datetime.now(UTC)),
        given(revision_status="failed"),
        given(last_change="failed"),
        given(revision_source="r2"),
        given(path="docs/other.txt"),
        given(collection="B"),
    ):
        assert needs_ingest(taken, listing())
        assert not unconfirmed(taken, listing())
        assert not only_lost(taken, listing())


# --- criterion 5: each end of the fetch, beside the same with an item that is ``stale`` -----------

STALE_ITEM, LOST_ITEM = "stale-LIVE-CANARY-8", "lost-LIVE-CANARY-9"


def text(number: int, item: str) -> bytes:
    return f"r{number} of {item}".encode()


@contextmanager
def refusing(
    hold: HoldRig,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception] = ContentStoreUnavailable,
) -> Iterator[None]:
    """The store takes no object."""

    async def refused(*_: object) -> None:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(hold.rig.store, "_write", refused)
        yield


async def two_items(hold: HoldRig, loss: str) -> None:
    """Both hold r0 and then r1. One is ``stale``, the content of the other is lost."""
    for number in (0, 1):
        for item in (STALE_ITEM, LOST_ITEM):
            if number:
                hold.rig.backend.change(item, text(number, item))
            else:
                hold.add(item, "B", "g")
                hold.rig.backend.items[item].content = text(number, item)
        await hold.rig.sync()
    await make_stale(hold, STALE_ITEM)
    await LOSSES[loss](hold, LOST_ITEM)
    assert await state_of(hold.rig, LOST_ITEM) == INDEXED
    hold.forget_reads()


def fails(error: Exception) -> Callable[[HoldRig, str], None]:
    def act(hold: HoldRig, item: str) -> None:
        hold.connector.fail_fetch[item] = error

    return act


def gives(number: int) -> Callable[[HoldRig, str], None]:
    def act(hold: HoldRig, item: str) -> None:
        hold.connector.lagging[item] = text(number, item)

    return act


def moves_on(number: int) -> Callable[[HoldRig, str], None]:
    """The source moves on to revision ``number`` after its listing: it gives what it fetched."""

    def act(hold: HoldRig, item: str) -> None:
        before = hold.connector.hooks.get("discovered")

        async def moved(*_: str) -> None:
            if before is not None:
                await before("")
            hold.rig.backend.items[item].content = text(number, item)

        hold.connector.hooks["discovered"] = moved

    return act


def other_bytes(hold: HoldRig, _: str) -> None:
    def other(found: FetchedItem) -> FetchedItem:
        return dataclasses.replace(found, content=b"other bytes")

    hold.connector.edit_fetched = other


# content that was fetched is read twice before the question (M12-104)
TWICE = ("fetch", "permissions", "permissions")


@dataclasses.dataclass(frozen=True)
class End:
    """What the fetch ends as. ``counts`` are those of the two items together, but for
    ``content_lost``."""

    act: Callable[[HoldRig, str], None]
    counts: dict[str, int]
    seen_by: list[str] = dataclasses.field(default_factory=lambda: ONLY_H)
    kept: bool = False
    reads: tuple[str, ...] = ("fetch", "permissions")  # of one item
    lost_turns_stale: bool = False


# Nothing confirms an item that is kept: the read takes away and lets nobody in, and ``g`` and ``h``
# have no one in both (M12-100 decision 4 a, amendment 7).
KEPT = partial(End, counts={"unconfirmed": 2, "held_back": 2}, seen_by=[], kept=True)
WRITTEN = {"changed": 2, "fetched": 2}
ENDS = {
    "the stored revision": End(gives(1), WRITTEN, reads=TWICE),
    "a revision never held": End(moves_on(3), WRITTEN, reads=TWICE),
    # read twice, since the source never gives it (decision 5); then ``stale``
    "an older revision": KEPT(gives(0), reads=TWICE * 2, lost_turns_stale=True),
    "failed": KEPT(fails(ConnectorError("no answer"))),
    "contract violation": KEPT(fails(ContractViolation("violation"))),
    # its permissions are not asked for, and the text is ``stale`` (amendment 1)
    "denied": End(fails(ItemDenied("denied")), {"unconfirmed": 2}, [], True, ("fetch",), True),
    "too large": KEPT(fails(ItemTooLarge("too large"))),
    "gone": End(fails(ItemGone("gone")), {"deleted": 2}, [], reads=("fetch",)),
    "other bytes": End(other_bytes, {"failed": 2}, [], reads=TWICE),
}


def without_coverage(part: tuple[Any, ...]) -> tuple[Any, ...]:
    tables, asset = part
    return {name: rows for name, rows in tables.items() if name != "coverage_items"}, asset


async def said(hold: HoldRig, item: str) -> dict[str, Any]:
    """Everything the catalog says of the item but its coverage, with the revisions by their
    numbers and only the last change."""
    names = {revision_of(text(number, item)): number for number in range(4)}
    current = (await hold.rig.asset(item))[3]
    return {
        "deleted": await hold.deleted(item),
        "current": current and names[(await hold.rig.current_revision(item))[0]],
        "revisions": [(names[found], *rest) for found, *rest in await hold.rig.revisions(item)],
        "last change": (await log(hold, item))[-1][0],
        "evidence": await hold.rig.current_evidence(item),
        "seen by": await hold.seen_by(item),
    }


@pytest.mark.parametrize("loss", LOSSES)
@pytest.mark.parametrize("name", ENDS)
async def test_the_fetch_ends_as_that_of_a_stale_item(hold: HoldRig, name: str, loss: str) -> None:
    """Mutations: write the item without asking ``_confirms``; answer for it in ``needs_ingest``."""
    end = ENDS[name]
    await two_items(hold, loss)
    before = {item: await kept_part(hold, item) for item in (STALE_ITEM, LOST_ITEM)}
    changes = {item: await log(hold, item) for item in before}
    for item in before:
        only_h(hold, item)  # the permissions change in the same step
        end.act(hold, item)
    order = record_order(hold, LOST_ITEM)

    await hold.rig.reconcile()

    counts = await hold.counts()
    assert counts.pop("content_lost") == 1
    counts.pop("evidence_unreadable", None)
    assert counts == end.counts
    assert sorted(hold.connector.fetched) == sorted([*before] * end.reads.count("fetch"))
    assert order == list(end.reads)
    assert await said(hold, LOST_ITEM) == await said(hold, STALE_ITEM)
    assert await hold.seen_by(LOST_ITEM) == end.seen_by
    for item in before:
        after, then = await kept_part(hold, item), before[item]
        if item == LOST_ITEM and end.lost_turns_stale:  # its coverage row alone
            after, then = without_coverage(after), without_coverage(then)
        assert (after == then) is end.kept
        assert len(await log(hold, item)) == len(changes[item]) + (not end.kept)
    if end.kept:
        assert (await state_of(hold.rig, STALE_ITEM), await state_of(hold.rig, LOST_ITEM)) == (
            STALE,
            STALE if end.lost_turns_stale else INDEXED,
        )
    else:
        assert await state_of(hold.rig, LOST_ITEM) == await state_of(hold.rig, STALE_ITEM)
        await check(hold.rig)


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_lost_item_is_asked_for_until_the_source_gives_it(hold: HoldRig, loss: str) -> None:
    await LOSSES[loss](hold, B1)
    hold.connector.fail_fetch[B1] = ItemDenied("denied")
    before = await kept_part(hold, B1)
    hold.forget_reads()
    for run in (1, 2):
        await hold.rig.reconcile()
        await extract(hold)
        assert hold.connector.fetched == [B1] * run
        # a denied text is ``stale`` (M12-100 amendment 1)
        assert without_coverage(await kept_part(hold, B1)) == without_coverage(before)
        assert await state_of(hold.rig, B1) == STALE
        counts = await hold.counts()
        # once it is ``stale`` it is fetched for that too, and not only for its lost content
        assert (counts.get("content_lost", 0), counts["unconfirmed"]) == (run == 1, 1)
        assert not await there(hold, B1)

    hold.connector.fail_fetch.clear()
    await hold.rig.reconcile()
    await extract(hold)
    assert await there(hold, B1)
    assert await stalled(hold, B1) is None
    assert await hold.seen_by(B1) == ALL
    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == []
    assert "content_lost" not in await hold.counts()


@pytest.mark.parametrize("loss", LOSSES)
@pytest.mark.parametrize("method", ["fetch", "permissions"])
async def test_a_rate_limit_leaves_the_item_untouched(
    hold: HoldRig, method: str, loss: str
) -> None:
    await LOSSES[loss](hold, B1)
    before = await hold.contents([B1])
    limit = SourceLimit(hold)
    limit.reset((method, B1))
    counts = await limited_reconcile(hold, "r1")
    assert limit.late == []
    assert counts.get("content_lost", 0) == (method == "permissions")  # after the fetch
    assert await hold.contents([B1]) == before
    assert await hold.seen_by(B1) == ALL


@pytest.mark.parametrize("loss", LOSSES)
@pytest.mark.parametrize("answers", [True, False])
async def test_a_sync_between_the_snapshot_and_the_write_wins(
    hold: HoldRig, answers: bool, loss: str
) -> None:
    await LOSSES[loss](hold, B1)
    if not answers:
        hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    left: list[Any] = []

    async def between() -> None:
        hold.connector.fail_fetch.clear()
        hold.edit(B1, "by the sync")
        await hold.rig.sync()
        left.append(await kept_part(hold, B1))
        only_h(hold, B1)

    # B1 is listed first: the pause is at the first call.
    hold.rig.backend.items = {B1: hold.rig.backend.items.pop(B1), **hold.rig.backend.items}
    await reconcile_between(hold.rig, "permissions", between)
    [(status, counts)] = [run[1:] for run in await hold.rig.runs() if run[0] == "reconcile"]
    assert (status, counts["skipped_concurrent"]) == ("succeeded", 1)
    assert "unconfirmed" not in counts
    assert [await kept_part(hold, B1)] == left
    assert await hold.seen_by(B1) == []  # the reconcile's read only takes away (M12-100)
    assert await there(hold, B1)


async def test_a_stall_that_goes_meanwhile_is_no_change_of_the_item(hold: HoldRig) -> None:
    """``content_lost`` is not compared: the item is written as if the stall were there."""
    await by_a_stall(hold, B1)

    async def between() -> None:
        assert await hold.rig.rows("DELETE FROM extraction_stalls RETURNING 1") == [(1,)]

    await reconcile_between(hold.rig, "permissions", between)
    counts = await hold.counts()
    assert (counts["content_lost"], counts["changed"]) == (1, 1)
    assert "skipped_concurrent" not in counts
    assert await there(hold, B1)
    assert await hold.seen_by(B1) == ALL


# --- the next attempt, and a ``put`` that fails (the amendment) -----------------------------------


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_run_that_is_limited_ends_at_its_next_attempt(callless: HoldRig, loss: str) -> None:
    """The source answers fewer reads for one attempt than fetching every lost item twice takes.
    Mutation: a stall counted whenever its content was put."""
    hold = callless
    names = [f"lost-{number}" for number in range(6)]
    for name in names:
        hold.add(name, "B", "g")
    await hold.rig.sync()
    await LOSSES[loss](hold, *names)
    hold.forget_reads()
    limit = SourceLimit(hold)
    job = make_job("reconcile", hold.rig.source_id)
    job = dataclasses.replace(job, created_at=hold.rig.clock())  # as the reads are dated
    limit.reset(budget=9)
    with pytest.raises(RateLimited):
        await reconcile.reconcile(hold.rig.env, job)
    healed = [name for name in names if await there(hold, name)]
    assert 0 < len(healed) < len(names)

    # Each item costs three reads without ``still_gives``: the question is a ``fetch`` (M12-100).
    limit.reset(budget=20)
    await reconcile.reconcile(hold.rig.env, dataclasses.replace(job, attempts=2))

    assert not {item for method, item in limit.answered if method == "fetch"} & set(healed)
    counts = await hold.counts()
    left = len(names) - len(healed)
    assert (counts["content_lost"], counts["changed"]) == (left, left)
    assert "replayed" not in counts
    for name in names:
        assert await there(hold, name)
        assert await hold.seen_by(name) == ALL


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_healed_item_stays_visible_when_the_source_fails_in_the_retry(
    callless: HoldRig, loss: str
) -> None:
    """Mutation: as above."""
    hold = callless
    await LOSSES[loss](hold, B1)
    await first_attempt(hold)
    assert await there(hold, B1)
    before = await kept_part(hold, B1)
    hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    hold.forget_reads()
    await retry(hold)
    assert B1 not in hold.connector.fetched
    assert await kept_part(hold, B1) == before
    assert await hold.seen_by(B1) == ALL


async def test_a_put_that_fails_after_its_first_step_costs_one_round(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is young and the object is not there: the next run leaves the item alone, and the
    extraction after it meets the loss again."""
    await by_a_stall(hold, B1)
    before = await kept_part(hold, B1)

    with refusing(hold, monkeypatch):
        await run_reconcile(hold, "r1")
    hold.forget_reads()
    await run_reconcile(hold, "r2")
    assert hold.connector.fetched == []
    assert await kept_part(hold, B1) == before
    assert await hold.seen_by(B1) == ALL
    assert not await there(hold, B1)
    await extract(hold)
    assert await stalled(hold, B1) == "blob_missing"

    await run_reconcile(hold, "r3")
    await extract(hold)
    assert hold.connector.fetched == [B1]
    assert await there(hold, B1)
    assert await stalled(hold, B1) is None


# --- a store that refuses writes (amendment 2, and ``docs/work/M12-95.md``) -----------------------


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_refusing_store_holds_up_no_revocation_and_no_deletion(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch, loss: str
) -> None:
    """The lost item is read first, in a slice of its own. It went from one group to another, so
    nobody sees its old content (``docs/work/M12-95.md`` decision 3). Mutations: the error let
    through; the read recorded as it is."""
    await LOSSES[loss](hold, B1)
    before = await kept_part(hold, B1)
    items = hold.rig.backend.items
    for item, groups in ((A1, ["h"]), (B1, ["h"]), (B2, [])):
        items[item].principals = tuple(hold.rig.principal(group) for group in groups)
    hold.quietly(lambda: hold.rig.backend.delete(LOOSE))
    batch_size(hold, 1)
    hold.forget_reads()

    with refusing(hold, monkeypatch):
        await run_reconcile(hold, "r1")

    assert hold.reads()[0] == B1
    counts = await hold.counts()
    assert (counts["content_lost"], counts["unconfirmed"], counts["deleted"]) == (1, 1, 1)
    assert await hold.deleted(LOOSE)
    assert await hold.seen_by(A1) == ONLY_H
    assert await hold.seen_by(B2) == []
    assert await hold.seen_by(B1) == []
    assert await kept_part(hold, B1) == before
    assert not await there(hold, B1)


@pytest.mark.parametrize("loss", LOSSES)
async def test_after_three_refusals_no_other_lost_item_is_fetched(
    hold: HoldRig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    loss: str,
) -> None:
    """Their permissions are read all the same, and all heal when the store takes writes again.
    Mutation: the stop left out."""
    lost_items = [A1, B1, B2, LOOSE]
    await LOSSES[loss](hold, *lost_items)
    hold.forget_reads()
    with refusing(hold, monkeypatch), caplog.at_level(logging.WARNING, "brain.core"):
        await run_reconcile(hold, "r1")
    assert len(hold.connector.fetched) == 3
    assert sorted(hold.connector.permission_reads) == sorted(hold.rig.backend.items)
    counts = await hold.counts()
    assert (counts["content_lost"], counts["unconfirmed"]) == (3, 4)
    [record] = [r for r in caplog.records if r.name == "brain.core.store_refusals"]
    assert vars(record)["fields"] == {
        "source_id": str(hold.rig.source_id),
        "count": 4,
        "error": "ContentStoreUnavailable",
    }

    await extract(hold)  # a refused ``put`` made the rows of the three young: met again here
    await run_reconcile(hold, "r2")
    for item in lost_items:
        assert await there(hold, item)
        assert await hold.seen_by(item) == ALL


async def test_an_object_that_the_store_gives_back_wrong_is_a_refusal_too(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every error of the content store counts. Mutation: only an unreachable store caught."""
    lost_items = [A1, B1, B2, LOOSE]
    await by_the_ledger(hold, *lost_items)
    hold.forget_reads()
    with refusing(hold, monkeypatch, ContentIntegrityError):
        await run_reconcile(hold, "r1")
    assert len(hold.connector.fetched) == 3
    counts = await hold.counts()
    assert (counts["content_lost"], counts["unconfirmed"]) == (3, 4)
    for item in lost_items:
        assert await hold.seen_by(item) == ALL


@pytest.mark.parametrize("failing", [A1, B1, B2])
async def test_an_error_of_the_source_at_one_lost_item_does_not_stop_the_others(
    hold: HoldRig, failing: str
) -> None:
    """Only a refusal by the store does. Mutation: the stop taken for a fetch that failed."""
    lost_items = [A1, B1, B2]
    await by_the_ledger(hold, *lost_items)
    hold.connector.fail_fetch[failing] = ConnectorError("no answer")
    hold.forget_reads()

    await run_reconcile(hold, "r1")

    assert sorted(hold.connector.fetched) == sorted(lost_items)
    for item in lost_items:
        assert await there(hold, item) is (item != failing)


async def test_a_refusal_after_an_earlier_attempt_wrote_the_item_hides_it_until_it_is_stored(
    callless: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exception of M12-22 decision 4: the run's key is logged, and nothing confirms what it
    left. The content was lost again between the attempts. An item that is hidden is not read, so it
    stays hidden in the next run too (``docs/work/M12-95.md`` decision 3)."""
    hold = callless
    await by_the_ledger(hold, B1)
    await first_attempt(hold)
    assert await there(hold, B1)
    await by_the_ledger(hold, B1)
    with refusing(hold, monkeypatch):
        await retry(hold)
        assert await hold.seen_by(B1) == []
        await run_reconcile(hold, "r2")
    assert (await hold.counts())["unconfirmed"] == 1
    assert await hold.seen_by(B1) == []
    await run_reconcile(hold, "r3")
    assert await there(hold, B1)
    assert await hold.seen_by(B1) == ALL


async def a_stale_item(hold: HoldRig) -> None:
    await make_stale(hold, B2)


async def a_stale_item_whose_content_is_lost(hold: HoldRig) -> None:
    await make_stale(hold, B2)
    await by_the_ledger(hold, B2)


@pytest.mark.parametrize("other", [a_stale_item, a_stale_item_whose_content_is_lost])
async def test_the_refusal_for_a_stale_item_keeps_it_as_a_lost_one(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch, other: Callable[[HoldRig], Awaitable[None]]
) -> None:
    """``docs/work/M12-95.md`` decision 2. Mutation: the store's error raised for it."""
    await by_the_ledger(hold, B1)
    await other(hold)
    before = await kept_part(hold, B2)
    with refusing(hold, monkeypatch):
        await run_reconcile(hold, "r1")
    assert (await hold.counts())["unconfirmed"] == 2
    assert await kept_part(hold, B2) == before


async def test_the_refusal_for_a_new_item_fails_the_attempt_beside_a_kept_one(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await by_the_ledger(hold, B1)
    hold.quietly(lambda: hold.add(NEW, "B", "g"))
    with refusing(hold, monkeypatch), pytest.raises(ContentStoreUnavailable):
        await run_reconcile(hold, "r1")
    status, counts = await last_run(hold)
    assert (status, counts["unconfirmed"], counts["not_stored"]) == ("failed", 1, 1)


# --- criteria 4 and 6: nothing else ---------------------------------------------------------------


async def test_a_source_without_a_loss_costs_one_statement_and_no_request(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await extract(hold)
    connect, given = counted(hold)

    async def never(*_: object) -> None:
        raise AssertionError("a reconcile does not ask the store")

    for name in ("exists", "get", "stored", "put"):
        monkeypatch.setattr(hold.rig.store, name, never)
    monkeypatch.setattr(hold.rig, "env", dataclasses.replace(hold.rig.env, connect=connect))
    hold.forget_reads()
    await hold.rig.reconcile()
    asked = [query for _, query in given if "extraction_stalls" in query]
    assert len(asked) == 1
    assert [query for _, query in given if "content_objects" in query] == asked
    assert hold.connector.fetched == []
    assert sorted(hold.connector.permission_reads) == sorted(hold.rig.backend.items)
    assert await hold.counts() == {}


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_lost_item_that_the_listing_skips_is_not_fetched(hold: HoldRig, loss: str) -> None:
    """At its stored revision; ``B2`` is ``stale`` and shows that the reconcile checks at all."""
    await LOSSES[loss](hold, B1)
    await make_stale(hold, B2)
    hold.rig.backend.skipped[B1] = "excluded"
    before = await kept_part(hold, B1)
    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == [B2]
    assert await kept_part(hold, B1) == before
    assert "content_lost" not in await hold.counts()


@pytest.mark.parametrize("loss", LOSSES)
async def test_a_lost_item_of_a_retired_collection_is_not_fetched(hold: HoldRig, loss: str) -> None:
    """One stored in the collection, one the listing now names under it. Mutation: ignore the
    hold."""
    await LOSSES[loss](hold, A1, B1)
    await hold.retire("A")
    hold.relist(B1, "A")
    before, named = await hold.contents([A1]), await kept_part(hold, B1)
    hold.forget_reads()
    await hold.rig.reconcile()
    assert not {A1, B1} & set(hold.reads())
    assert "content_lost" not in await hold.counts()
    assert await hold.contents([A1]) == before
    assert await kept_part(hold, B1) == named
    assert await hold.seen_by(B1) == []

    await hold.reinstate("A")
    await hold.rig.reconcile()
    for item in (A1, B1):
        assert await there(hold, item)
        assert await hold.seen_by(item) == ALL


async def test_a_stall_with_another_reason_is_no_loss(hold: HoldRig) -> None:
    for item, reason, extractor in (
        (B1, "service_unavailable", "fake"),
        (LOOSE, "result_not_reproduced", None),
    ):
        asset, _, _, revision, _ = await hold.rig.asset(item)
        await hold.rig.rows(
            "INSERT INTO extraction_stalls (revision_id, asset_id, selection, reason, extractor, "
            "attempts, first_at, last_at) VALUES (%s, %s, 's', %s, %s, 1, now(), now())",
            revision,
            asset,
            reason,
            extractor,
        )
    await hold.rig.reconcile()
    assert hold.connector.fetched == []
    assert await hold.counts() == {}
