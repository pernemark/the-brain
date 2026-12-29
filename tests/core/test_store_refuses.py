"""A content store that refuses writes holds back neither withdrawn rights nor deletions, and gives
nobody an old text: what holds for a ``sync`` and a ``reconcile`` alike (``docs/work/M12-95.md``
criteria 1 to 4, 7 and 10). What only one of them does is in ``test_ingest_refused`` and
``test_reconcile_refused``.

Real PostgreSQL through the real handlers, the fake connector and store. Synthetic data only.
Visibility is asked of ``brain.permissions``. *Kept* is as in ``test_reconcile_unconfirmed``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest

from brain.core.catalog import evidence
from brain.core.connector_api import ConnectorError, PermissionUnknown, RateLimited
from brain.core.content_store import ContentIntegrityError
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.coverage_support import check, state_of
from tests.core.limit_support import ALL, ONLY_H, SourceLimit, batch_size, is_current, pass_note
from tests.core.retired_support import A1, A2_PUBLIC, B1, B2, LOOSE, NEW, HoldRig, hold_rig
from tests.core.store_refusal_support import (
    HANDLERS,
    Refusing,
    Tries,
    grant,
    kept_but_place,
    principals,
    queued,
)
from tests.core.test_reconcile_unconfirmed import kept_part

pytestmark = pytest.mark.anyio

MANY = [f"m{n}-LIVE-CANARY-{n}" for n in range(6)]


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


@pytest.fixture
def store(hold: HoldRig) -> Refusing:
    return Refusing(hold.rig.store)


@pytest.fixture(params=HANDLERS)
def tries(hold: HoldRig, request: pytest.FixtureRequest) -> Tries:
    return Tries(hold, request.param)


async def with_many(hold: HoldRig, count: int = len(MANY)) -> list[str]:
    """More items, stored, for ``g``."""
    items = [f"m{n}-LIVE-CANARY-{n}" for n in range(count)]
    for item in items:
        hold.add(item, "B", "g")
    await hold.rig.sync()
    hold.forget_reads()
    return items


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("order", ["withdrawn first", "refused first"])
@pytest.mark.parametrize(("handler", "size"), [("sync", 100), ("reconcile", 1), ("reconcile", 100)])
async def test_what_needs_no_store_is_written_in_the_first_attempt(
    hold: HoldRig, store: Refusing, handler: str, size: int, order: str
) -> None:
    """Red on main. Two items lost a reader, one is deleted; one is new, one changed and one moved.
    A sync has them in one batch (the later ones wait: ``test_ingest_refused``), a reconcile in
    slices of one item too. Mutations: the error let
    through at the first refusal; raised before the deletions; none raised; a key logged for the
    missing item; a new item made without content; the checkpoint saved."""
    batch_size(hold, size)
    tries = Tries(hold, handler)
    changed, moved, gone = A2_PUBLIC, B1, LOOSE

    def refused() -> None:
        hold.edit(changed)
        hold.move(moved, "A")
        hold.add(NEW, "B", "g")

    def withdrawn() -> None:
        grant(hold, A1, "h")
        hold.rig.backend.items[A1].principals = principals(hold)
        grant(hold, B2)
        hold.rig.backend.delete(gone)

    for act in (withdrawn, refused) if order == "withdrawn first" else (refused, withdrawn):
        act()
    before = {item: await kept_but_place(hold, item) for item in (changed, moved)}
    checkpoint, note = await hold.rig.checkpoint(), await pass_note(hold)
    store.everything = True

    counts = await tries.fails()

    assert counts["not_stored"] == (5 if handler == "sync" else 3)
    assert counts["deleted"] == 1
    assert await hold.deleted(gone)
    assert await hold.seen_by(A1) == await hold.seen_by(B2) == []
    assert not await hold.exists(NEW)
    for item, kept in before.items():
        assert await kept_but_place(hold, item) == kept
        assert await hold.seen_by(item) == ALL
    assert await hold.stored_in(moved) == await hold.collection_id("A")  # M12-96, amendment 2
    assert await state_of(hold.rig, changed) == ("indexed", None)
    assert await state_of(hold.rig, moved) == ("stale", "newer_revision")  # amendment 3
    assert await hold.rig.checkpoint() == checkpoint
    assert await pass_note(hold) == note
    assert await queued(hold) == []
    await check(hold.rig)


@pytest.mark.parametrize("error", [ContentIntegrityError])
async def test_an_object_that_is_stored_wrong_is_a_refusal(
    hold: HoldRig, store: Refusing, tries: Tries, error: type[Exception]
) -> None:
    hold.edit(B1)
    grant(hold, A1)
    store.everything, store.error = True, error
    await tries.fails(error)
    assert await hold.seen_by(A1) == []


async def test_an_error_of_the_source_at_one_item_is_no_refusal(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """The items behind it are fetched and stored, and the run succeeds."""
    items = await with_many(hold)
    for item in items:
        hold.edit(item)
    hold.connector.fail_fetch[items[1]] = ConnectorError("no answer")
    counts = await tries.succeeds()
    assert (counts["fetched"], counts["failed"]) == (5, 1)
    assert "not_stored" not in counts
    assert [await is_current(hold, item) for item in items] == [n != 1 for n in range(6)]


async def test_an_error_of_the_database_is_no_refusal(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """Mutation: it is taken for one."""
    hold.edit(B1)
    store.everything, store.error = True, OSError
    counts = await tries.fails(OSError)
    assert "not_stored" not in counts


# --- criterion 2: what the read of the permissions does -------------------------------------------

PEOPLE: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...] | None]] = {
    # what was stored, what the source says now, who is recorded (None: ``error``): the read where
    # it names nobody new, else those in both (M12-100 decision 4 a)
    "fewer": (("g", "h"), ("h",), ("h",)),
    "nobody": (("g",), (), ()),
    "the same": (("g",), ("g",), ("g",)),
    "others": (("g",), ("h",), None),
    "some gone, some new": (("g", "h"), ("h", "k"), ("h",)),
    "more": (("h",), ("g", "h"), ("h",)),
    "public to a group": (("public",), ("g",), ("g",)),
    "a group to public": (("g",), ("public",), ("g",)),
}


async def fails_five_times(tries: Tries, item: str, seen: list[str]) -> None:
    for _ in range(5):
        await tries.fails()
        assert await tries.hold.seen_by(item) == seen


@pytest.mark.parametrize("name", PEOPLE)
async def test_the_permissions_take_away_and_do_not_give(
    hold: HoldRig, store: Refusing, tries: Tries, name: str
) -> None:
    """Mutations: the read recorded whatever it names; thrown away when it names somebody new;
    ``error`` when nobody lost anything."""
    held, given, end = PEOPLE[name]
    grant(hold, B1, *held)
    await hold.rig.sync()
    before = (await hold.rig.evidence_rows(B1))[-1]
    kept = await kept_part(hold, B1)
    hold.edit(B1, "redacted")
    grant(hold, B1, *given)
    store.everything = True

    await tries.fails()

    now = (await hold.rig.evidence_rows(B1))[-1]
    status, names = await hold.rig.current_evidence(B1)
    assert now[2] > before[2]
    if end is None:
        assert (status, names) == ("error", [])
        seen = []
    else:
        assert (status, sorted(names)) == ("known", sorted(principals(hold, *end)))
        seen = {("h",): ONLY_H, ("g",): ALL, (): []}[end]
    assert await hold.seen_by(B1) == seen
    await tries.fails()
    assert await hold.seen_by(B1) == seen
    assert await kept_part(hold, B1) == kept

    store.accept()
    await tries.succeeds()
    assert await is_current(hold, B1)
    everybody = {"nobody": [], "others": ONLY_H, "some gone, some new": ONLY_H, "fewer": ONLY_H}
    assert await hold.seen_by(B1) == everybody.get(name, ALL)


async def test_who_is_new_never_sees_the_old_content(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    grant(hold, B1, "h")
    await hold.rig.sync()
    hold.edit(B1, "redacted")
    grant(hold, B1, "g", "h")
    store.everything = True
    await fails_five_times(tries, B1, ONLY_H)
    store.accept()
    await Tries(hold, tries.job.kind).succeeds()
    assert await is_current(hold, B1)
    assert await hold.seen_by(B1) == ALL


@pytest.mark.parametrize("answer", ["unknown", "error"])
async def test_a_read_that_fails_hides_the_item(
    hold: HoldRig, store: Refusing, tries: Tries, answer: str
) -> None:
    hold.edit(B1)
    failure = PermissionUnknown("no") if answer == "unknown" else ConnectorError("no")
    hold.connector.fail_permissions[B1] = failure
    store.everything = True
    counts = await tries.fails()
    assert counts["evidence_unreadable"] == 1
    assert await hold.rig.current_evidence(B1) == (answer, [])
    assert await hold.seen_by(B1) == []


@pytest.mark.parametrize("held", ["unknown", "error", "missing"])
async def test_an_item_that_is_hidden_is_not_read_and_stays_hidden(
    hold: HoldRig, store: Refusing, tries: Tries, held: str
) -> None:
    """Over later attempts and runs too, until its content is stored."""
    asset = (await hold.rig.asset(B1))[0]
    async with await hold.connect() as conn:
        if held == "missing":
            await conn.execute(
                "UPDATE assets SET current_evidence_id = NULL WHERE id = %s", (asset,)
            )
        else:
            await evidence.record_unreadable(conn, asset, held, hold.rig.clock())
    hold.edit(B1)
    store.everything = True
    rows = await hold.rig.evidence_rows(B1)
    hold.forget_reads()
    for job in (tries, tries, Tries(hold, tries.job.kind)):
        await job.fails()
    assert B1 not in hold.connector.permission_reads
    assert await hold.rig.evidence_rows(B1) == rows
    assert await hold.seen_by(B1) == []
    store.accept()
    await Tries(hold, tries.job.kind).succeeds()
    assert await hold.seen_by(B1) == ALL


# --- criterion 3 ----------------------------------------------------------------------------------


def everything_moves(hold: HoldRig) -> None:
    hold.edit(A1)
    hold.move(B1, "A")
    hold.add(NEW, "B", "g", "h")
    grant(hold, A2_PUBLIC, "h")
    hold.rig.backend.rename(B2, "docs/renamed.txt")
    hold.rig.backend.delete(LOOSE)


async def catalog_of(hold: HoldRig) -> dict[str, list[Any]]:
    """What the catalog says of every item, without ids, times and the number of evidence rows."""
    source = "WHERE a.source_id = %s ORDER BY a.external_id"
    queries = {
        "items": "SELECT a.external_id, a.path, a.title, a.canonical_url, a.deleted_at IS NULL, "
        "r.source_revision, r.crawl_status, r.content_hash, c.external_id, e.status, "
        "cardinality(e.principals) FROM assets a "
        "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
        "LEFT JOIN collections c ON c.id = a.collection_id "
        f"LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id {source}",
        "coverage": "SELECT a.external_id, i.state, i.reason FROM coverage_items i "
        f"JOIN assets a ON a.id = i.asset_id {source}",
        "log": "SELECT a.external_id, l.kind FROM asset_changes l "
        f"JOIN assets a ON a.id = l.asset_id {source}, l.observed_at, l.kind",
    }
    return {name: await hold.rig.rows(q, hold.rig.source_id) for name, q in queries.items()}


async def test_the_next_attempt_brings_everything_when_the_store_takes_it(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """The end is that of a twin that never met a refusal. Mutations: a key logged for the missing
    item; the checkpoint saved."""
    everything_moves(hold)
    store.everything = True
    for _ in range(2):
        await tries.fails()
        # ``public`` to ``h`` names nobody new: recorded as it is (M12-100 decision 4 a)
        assert await hold.seen_by(A2_PUBLIC) == ONLY_H
    store.accept()

    counts = await tries.succeeds()

    assert "not_stored" not in counts
    assert sorted(await queued(hold)) == ["extract", "notify"]
    for item in (A1, A2_PUBLIC, B1, B2, NEW):
        assert await is_current(hold, item)
        assert await hold.seen_by(item) == (ONLY_H if item == A2_PUBLIC else ALL)
    await check(hold.rig)
    with temporary_database(services.database_url()) as url:
        async with hold_rig(url) as twin:
            everything_moves(twin)
            await Tries(twin, tries.job.kind).succeeds()
            assert await catalog_of(hold) == await catalog_of(twin)


# --- criterion 4: one object, and the counts ------------------------------------------------------


@pytest.mark.parametrize("place", range(6))
async def test_one_refused_object_keeps_no_other_item_from_its_content(
    hold: HoldRig, store: Refusing, tries: Tries, place: int
) -> None:
    items = await with_many(hold)
    for item in items:
        hold.edit(item)
    store.contents = {hold.rig.backend.items[items[place]].content}
    counts = await tries.fails()
    assert (counts["fetched"], counts["not_stored"]) == (5, 1)
    assert [await is_current(hold, item) for item in items] == [n != place for n in range(6)]


@pytest.mark.parametrize(
    ("script", "asked"),
    [
        ([True, True, False] * 2, 6),
        ([True, True, True], 3),
        ([True, True, False] * 5 + [True, True], 14),
    ],
    ids=["two in a row", "three in a row", "ten in all"],
)
async def test_when_the_store_is_asked_no_more(
    hold: HoldRig, store: Refusing, tries: Tries, script: list[bool], asked: int
) -> None:
    """Mutations: a count that never starts again, or no count; no count of all. The permissions of
    the items that are not fetched are read all the same."""
    items = await with_many(hold, max(len(script), 6))
    for item in items:
        hold.edit(item)
    store.script = [*script, *[False] * 20]
    store.asked.clear()
    hold.forget_reads()
    counts = await tries.fails()
    assert len(store.asked) == len(hold.connector.fetched) == asked
    stored = asked - sum(script[:asked])
    assert (counts.get("fetched", 0), counts["not_stored"]) == (stored, len(items) - stored)
    assert set(items) <= set(hold.connector.permission_reads)


async def test_an_error_of_the_source_between_two_refusals_does_not_start_the_count_again(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    items = await with_many(hold)
    for item in items:
        hold.edit(item)
    hold.connector.fail_fetch[items[2]] = ConnectorError("no answer")
    store.everything = True
    hold.forget_reads()
    await tries.fails()
    assert hold.connector.fetched == items[:4]


# --- criterion 7: with a rate limit ---------------------------------------------------------------


def limits(items: Sequence[str]) -> dict[str, tuple[str, str]]:
    """``items[1]`` is the one whose content is refused."""
    return {
        "before it": ("fetch", items[0]),
        "at the read of its permissions": ("permissions", items[1]),
        "behind it, at a fetch": ("fetch", items[2]),
        "behind it, at a read": ("permissions", items[2]),
    }


@pytest.mark.parametrize("where", limits(MANY))
async def test_a_rate_limit_ends_the_run_as_a_limit(
    hold: HoldRig, store: Refusing, tries: Tries, where: str
) -> None:
    """Mutation: the store's error in place of the limit's."""
    items = await with_many(hold)
    for item in items:
        hold.edit(item)
    met = limits(items)[where]
    store.contents = {hold.rig.backend.items[items[1]].content}
    before = await hold.contents([met[1]])
    limit = SourceLimit(hold)
    limit.reset(met)

    counts = await tries.fails(RateLimited)

    assert limit.late == []
    assert await hold.contents([met[1]]) == before
    assert await hold.seen_by(met[1]) == ALL
    assert counts.get("not_stored", 0) == (where != "before it")
    # the limit leaves the question of ``items[0]`` open: it is left out too (M12-100 decision 8)
    assert counts["left_out"] == (5 if where.startswith("behind") else 6)
    assert not await is_current(hold, items[0])

    limit.reset()
    store.accept()
    await tries.succeeds()
    for item in items:
        assert await is_current(hold, item)
        assert await hold.seen_by(item) == ALL


async def test_the_wait_of_the_source_is_the_one_that_is_raised(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    hold.edit(B1)
    hold.edit(B2)
    store.contents = {hold.rig.backend.items[B1].content}
    SourceLimit(hold).reset(("fetch", B2))
    with pytest.raises(RateLimited) as caught:
        await tries.attempt()
    assert caught.value.retry_after == 60


# --- criterion 10 ---------------------------------------------------------------------------------


async def test_nothing_of_the_item_or_the_store_is_logged_or_kept_in_a_run(
    hold: HoldRig, store: Refusing, tries: Tries, caplog: pytest.LogCaptureFixture
) -> None:
    items = await with_many(hold)
    for item in items:
        hold.edit(item)
    hold.add(NEW, "B", "g")
    store.everything = True
    with caplog.at_level(logging.DEBUG, "brain"):
        for _ in range(5):
            await tries.fails()
    warnings = [r for r in caplog.records if r.name == "brain.core.store_refusals"]
    assert len(warnings) == 5
    said = [f"{r.getMessage()} {vars(r).get('fields')} {r.exc_info}" for r in caplog.records]
    for table in ("sync_runs", "jobs"):
        rows: list[Any] = await hold.rig.rows(f"SELECT row_to_json(t)::text FROM {table} t")
        said += [row[0] for row in rows]
    hashes = await hold.rig.rows("SELECT content_hash FROM asset_revisions")
    for secret in ("CANARY", "docs/", "sha256", *(row[0] for row in hashes)):
        assert not any(secret in text for text in said), secret
