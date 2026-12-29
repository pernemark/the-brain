"""A reconcile fetches a denied item again at the same revision (``docs/work/M12-26.md``).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store.
Synthetic data only. Visibility is asked of ``brain.permissions``: ``seen_by`` says who sees the
item, ``read_by`` who also gets content for it. "Kept" is as in ``test_reconcile_unconfirmed``. The
mutation each test turns red on is in its docstring.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import psycopg
import pytest

from brain.core import content_writes, item_writes
from brain.core.catalog import evidence
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import ConnectorError, ItemDenied, ItemGone
from brain.core.engine_counts import Counts
from brain.core.item_reads import Read
from brain.permissions import revision_facts
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check, state_of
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
    B1,
    B2,
    FRESHNESS,
    Callless,
    HoldRig,
    hold_rig,
)
from tests.core.test_reconcile_unconfirmed import (
    INDEXED,
    OUTCOMES,
    R3,
    STATES,
    first_attempt,
    kept_part,
    make_stale,
    only_h,
    record_order,
    retry,
    with_history,
)
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio

DENIED = ("denied", "denied")
FRESH = "fresh-LIVE-CANARY-8"  # denied from the start


@pytest.fixture
async def callless(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Callless) as made:
        yield made


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


async def make_denied(hold: HoldRig, item: str) -> None:
    """The current revision of ``item`` is denied, and the source would answer now."""
    if item in hold.rig.backend.items:
        hold.edit(item, "denied at first")
    else:
        hold.add(item, "B", "g")
    hold.connector.fail_fetch[item] = ItemDenied("denied")
    await hold.rig.sync()
    del hold.connector.fail_fetch[item]
    assert await state_of(hold.rig, item) == DENIED
    assert await hold.rig.current_revision(item) == (at_source(hold, item), "denied")
    # nobody sees it, its title neither (M12-100 amendment 1)
    assert (await hold.seen_by(item), await read_by(hold, item)) == ([], [])
    hold.forget_reads()


def at_source(hold: HoldRig, item: str) -> str:
    return revision_of(hold.rig.backend.items[item].content)


async def read_by(hold: HoldRig, item: str) -> list[str]:
    """The subjects that get content for ``item``, which is the source's current one."""
    asset_id = (await hold.rig.asset(item))[0]
    found = []
    async with await hold.connect() as conn:
        for subject in hold.subjects:
            within = scope(hold.rig.source_id, principals=subject)
            facts = await revision_facts.current(
                conn, subject, within, [asset_id], freshness=FRESHNESS
            )
            if asset_id in facts:
                assert facts[asset_id].source_revision == at_source(hold, item)
                found.append(subject.identity)
    return found


# --- criteria 1 and 3: the source answers again ---------------------------------------------------


@pytest.mark.parametrize("item", [FRESH, B1], ids=["from the start", "after content"])
async def test_a_denied_item_gets_its_content_when_the_source_answers(
    hold: HoldRig, item: str
) -> None:
    """Red on main. Mutation: leave ``denied`` out."""
    await make_denied(hold, item)
    changes = await log(hold, item)
    order = record_order(hold, item)

    await run_reconcile(hold, "r1", after_run=("a-pipeline",))
    assert hold.connector.fetched == [item]
    assert order == ["fetch", "permissions", "permissions"]  # read twice (M12-104)
    assert await hold.rig.current_revision(item) == (at_source(hold, item), "fetched")
    assert await state_of(hold.rig, item) == INDEXED
    after = await log(hold, item)
    assert (after[:-1], after[-1][0]) == (changes, "changed")
    assert await hold.rig.rows("SELECT kind FROM jobs") == [("a-pipeline",)]
    assert (await hold.seen_by(item), await read_by(hold, item)) == (ALL, ALL)
    counts = await hold.counts()
    assert (counts["changed"], counts["fetched"]) == (1, 1)
    assert "unconfirmed" not in counts
    await check(hold.rig)

    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == []
    assert await log(hold, item) == after


async def test_the_content_is_never_shown_to_a_group_that_lost_access_in_the_same_step(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source opens the content and takes the item from ``g`` while it is fetched. Mutation:
    read the evidence before the fetch."""
    await make_denied(hold, FRESH)
    during: list[list[str]] = []

    async def fetched(external_id: str) -> None:
        if external_id == FRESH:
            during.append(await read_by(hold, FRESH))
            only_h(hold, FRESH)

    async def permissions(external_id: str) -> None:
        if external_id == FRESH:
            during.append(await read_by(hold, FRESH))

    record_read = item_writes.record_read

    async def recorded(
        conn: psycopg.AsyncConnection[Any], asset_id: Any, read: Read, counts: Counts
    ) -> None:
        if asset_id == (await hold.rig.asset(FRESH))[0]:  # the content is written, not committed
            during.append(await read_by(hold, FRESH))
        await record_read(conn, asset_id, read, counts)

    hold.connector.hooks.update({"fetch": fetched, "permissions": permissions})
    monkeypatch.setattr(content_writes, "record_read", recorded)
    await hold.rig.reconcile()
    assert during == [[], [], [], []]
    assert (await hold.seen_by(FRESH), await read_by(hold, FRESH)) == (ONLY_H, ONLY_H)
    assert hold.connector.permission_reads.count(FRESH) == 2  # fetched: read twice (M12-104)


async def test_permissions_the_source_does_not_know_hide_the_item(hold: HoldRig) -> None:
    await make_denied(hold, FRESH)
    hold.rig.backend.unknown.add(FRESH)
    await hold.rig.reconcile()
    assert await state_of(hold.rig, FRESH) == INDEXED
    assert (await hold.seen_by(FRESH), await read_by(hold, FRESH)) == ([], [])


# --- criterion 2: the source does not answer yet --------------------------------------------------


@pytest.mark.parametrize("outcome", list(OUTCOMES))
async def test_an_item_that_stays_denied_is_asked_for_each_time_and_nothing_is_written(
    hold: HoldRig, outcome: str
) -> None:
    """Mutation: write the outcome of the fetch."""
    await with_history(hold, B1)  # r0 and r1 are held; the denied revision is a later one
    await make_denied(hold, B1)
    served = OUTCOMES[outcome]
    if isinstance(served, bytes):
        hold.connector.lagging[B1] = served
    else:
        hold.connector.fail_fetch[B1] = served
    before = await kept_part(hold, B1)
    order = record_order(hold, B1)
    each = ["fetch"] if outcome == "denied" else ["fetch", "permissions"]
    reads = each
    if outcome == "an older revision":  # content came: read twice (M12-104), and once more
        reads = ["fetch", "permissions", "permissions"] * 2
    for run, groups in ((1, "h"), (2, "g"), (3, "h")):
        hold.rig.backend.items[B1].principals = (hold.rig.principal(groups),)
        await hold.rig.reconcile()
        assert order == reads * run
        assert await kept_part(hold, B1) == before
        # whatever the permissions say, until a fetch of it is confirmed (M12-100 amendment 1)
        assert (await hold.seen_by(B1), await read_by(hold, B1)) == ([], [])
        counts = await hold.counts()
        assert counts["unconfirmed"] == 1
        assert not {"changed", "failed", "denied", "skipped", "fetched"} & set(counts)
    await check(hold.rig)

    hold.connector.fail_fetch.clear()
    hold.connector.lagging.clear()
    changes = await log(hold, B1)
    await hold.rig.reconcile()
    assert await hold.rig.current_revision(B1) == (at_source(hold, B1), "fetched")
    assert await state_of(hold.rig, B1) == INDEXED
    assert (await log(hold, B1))[:-1] == changes
    assert (await hold.seen_by(B1), await read_by(hold, B1)) == (ONLY_H, ONLY_H)


# --- criterion 4: gone, a retired collection, and a write that fails ------------------------------


async def test_a_denied_item_that_is_gone_is_deleted(hold: HoldRig) -> None:
    await make_denied(hold, FRESH)
    hold.connector.fail_fetch[FRESH] = ItemGone("gone")
    await hold.rig.reconcile()
    assert await hold.deleted(FRESH)
    assert await hold.seen_by(FRESH) == []
    assert await state_of(hold.rig, FRESH) is None
    await check(hold.rig)


async def test_a_denied_item_of_a_retired_collection_is_not_fetched(hold: HoldRig) -> None:
    """One stored in the collection, one the listing now names under it. Mutation: ignore the
    hold."""
    await make_denied(hold, A1)
    await make_denied(hold, B1)
    await hold.retire("A")
    hold.relist(B1, "A")
    before, named = await hold.contents([A1]), await kept_part(hold, B1)
    hold.forget_reads()
    await hold.rig.reconcile()
    assert not {A1, B1} & set(hold.reads())
    assert await hold.contents([A1]) == before
    assert await kept_part(hold, B1) == named
    assert await hold.seen_by(B1) == []

    await hold.reinstate("A")
    await hold.rig.reconcile()
    for item in (A1, B1):
        assert await state_of(hold.rig, item) == INDEXED
        assert await read_by(hold, item) == ALL


@pytest.mark.parametrize(
    "make",
    [make_denied, *STATES.values()],
    ids=["denied", *(f"{name} coverage" for name in STATES)],
)
async def test_the_failure_record_of_an_item_checked_again_names_the_listed_revision(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch, make: Callable[[HoldRig, str], Awaitable[None]]
) -> None:
    """The fetch brings a revision never held and the database refuses the evidence: that revision
    does not become current. Mutation: name the fetched one."""
    await with_history(hold, B1)
    await make(hold, B1)
    listed = at_source(hold, B1)

    async def moved_on(*_: str) -> None:  # after its listing: ``fetch`` and the question give it
        hold.rig.backend.items[B1].content = R3

    hold.connector.hooks["discovered"] = moved_on
    asset_id = (await hold.rig.asset(B1))[0]
    record = evidence.record

    async def refuse(conn: Any, asset: Any, *rest: Any) -> Any:
        if asset == asset_id:
            raise InvalidInput("injected")
        return await record(conn, asset, *rest)

    monkeypatch.setattr(evidence, "record", refuse)
    await hold.rig.reconcile()
    assert (await log(hold, B1))[-1][0] == "failed"
    assert (await hold.rig.current_revision(B1))[0] == listed
    assert revision_of(R3) not in {row[0] for row in await hold.rig.revisions(B1)}
    assert (await hold.rig.current_evidence(B1))[0] == "error"
    assert await hold.seen_by(B1) == []


# --- criterion 5: a sync in between, the retry, a rate limit --------------------------------------


@pytest.mark.parametrize("answers", [True, False])
async def test_a_sync_between_the_snapshot_and_the_write_wins(hold: HoldRig, answers: bool) -> None:
    await make_denied(hold, B1)
    if not answers:
        hold.connector.fail_fetch[B1] = ConnectorError("no answer")
    left: list[Any] = []

    async def between() -> None:
        hold.connector.fail_fetch.clear()
        hold.edit(B1, "by the sync")
        await hold.rig.sync()
        left.append(await kept_part(hold, B1))
        only_h(hold, B1)

    async def fetched_already(external_id: str) -> None:
        if external_id == B1 and hold.connector.hooks.pop("permissions", None) is not None:
            await between()

    hold.connector.hooks["permissions"] = fetched_already
    await hold.rig.reconcile()
    [(status, counts)] = [run[1:] for run in await hold.rig.runs() if run[0] == "reconcile"]
    assert (status, counts["skipped_concurrent"]) == ("succeeded", 1)
    assert "unconfirmed" not in counts
    assert [await kept_part(hold, B1)] == left
    assert await read_by(hold, B1) == []  # the reconcile's read only takes away (M12-100)


async def test_a_retry_leaves_an_item_that_got_its_content_as_it_is(callless: HoldRig) -> None:
    hold = callless
    await make_denied(hold, B1)
    await first_attempt(hold)
    before = await kept_part(hold, B1)
    assert await state_of(hold.rig, B1) == INDEXED
    hold.forget_reads()
    await retry(hold)
    assert B1 not in hold.connector.fetched
    assert await kept_part(hold, B1) == before
    assert await read_by(hold, B1) == ALL


@pytest.mark.parametrize("answers", [True, False])
async def test_a_retry_after_the_run_itself_recorded_the_denial(
    callless: HoldRig, answers: bool
) -> None:
    """The run's own key is logged, so the retry writes no content, and fails closed (M12-22
    decision 4 and its amendment). The next reconcile, under new keys, shows the item again if the
    source answers; a text that stays denied is seen by nobody (M12-100 amendment 1)."""
    hold = callless
    hold.quietly(lambda: hold.edit(B1, "seen by the reconcile"))
    hold.connector.fail_fetch[B1] = ItemDenied("denied")
    await first_attempt(hold)
    assert await state_of(hold.rig, B1) == DENIED
    before = await kept_part(hold, B1)
    if answers:
        hold.connector.fail_fetch.clear()
    await retry(hold)
    assert await kept_part(hold, B1) == before
    assert await hold.seen_by(B1) == []

    await run_reconcile(hold, "r2")
    assert await hold.seen_by(B1) == (ALL if answers else [])
    assert await read_by(hold, B1) == (ALL if answers else [])


@pytest.mark.parametrize("method", ["fetch", "permissions"])
async def test_a_rate_limit_leaves_a_denied_item_untouched(hold: HoldRig, method: str) -> None:
    await make_denied(hold, B1)
    before = await hold.contents([B1])
    limit = SourceLimit(hold)
    limit.reset((method, B1))
    await limited_reconcile(hold, "r1")
    assert (await last_run(hold))[0] == "failed"
    assert limit.late == []
    assert await hold.contents([B1]) == before
    assert await hold.seen_by(B1) == []


# --- criterion 6: not more ------------------------------------------------------------------------


async def test_a_denied_item_the_listing_skips_is_not_fetched(hold: HoldRig) -> None:
    """At the denied revision; ``B2`` is ``stale`` and shows that the reconcile checks at all."""
    await make_denied(hold, B1)
    await make_stale(hold, B2)
    hold.rig.backend.skipped[B1] = "excluded"
    before = await kept_part(hold, B1)
    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == [B2]
    assert await kept_part(hold, B1) == before
    assert "unconfirmed" not in await hold.counts()
