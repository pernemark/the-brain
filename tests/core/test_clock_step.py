"""A clock that steps back does not keep an earlier grant over a newer read (M12-28).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store
(``docs/work/M12-28.md``). The rig's clock is stepped, never the machine's, and nothing sleeps.
``T`` is the time of the first read, which grants ``g``. Visibility is asked of
``brain.permissions`` at given times. The mutation a test turns red on is in its docstring.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.catalog import evidence
from brain.core.catalog.errors import CatalogError
from brain.core.connector_api import PermissionUnknown
from brain.core.engine_counts import Counts
from brain.core.item_reads import KNOWN, Read
from brain.core.item_writes import record_read
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import Rig, reconcile_between
from tests.permissions.support import scope, user

pytestmark = pytest.mark.anyio

SECOND = timedelta(seconds=1)
MICROSECOND = timedelta(microseconds=1)
# Seconds between the two reads, the step back, and the age of the second read when it is used.
CASES = [
    (5, 3600, 1),
    (3500, 3600, 30),
    (5, 30, 30),
    (3590, 3600, 30),
    (3599, 3600, 2),
    (86390, 86400, 30),
]
STEPPED = (5, 3600, 1)


async def granted(rig: Rig, *groups: str) -> datetime:
    """Item ``a`` with content ``one``, read at the returned ``T`` with a grant to ``groups``."""
    rig.add("a", b"one", *groups)
    await rig.sync()
    return (await current(rig))[1]


async def current(rig: Rig) -> tuple[UUID, datetime]:
    """The id and the ``read_at`` of the current evidence."""
    found = await rig.one(
        "SELECT e.id, e.read_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id WHERE a.external_id = 'a'"
    )
    return found[0], found[1]


def grant(rig: Rig, *groups: str) -> None:
    rig.backend.set_permissions("a", [rig.principal(name) for name in groups])


def read_next(rig: Rig, at: datetime, age: timedelta = SECOND) -> None:
    """The next run starts just before ``at``, reads the permissions at ``at`` exactly and uses the
    read when it is ``age`` old."""

    async def before(_: str) -> None:
        rig.clock.set(at)

    async def after(_: str) -> None:
        rig.clock.set(at + age)

    # One read at that time: a second would be of the same moment, a kept answer (M12-104).
    rig.backend.at_one_moment = True
    rig.clock.set(at - SECOND)
    rig.connector.hooks.update(permissions=before, permissions_read=after)


def clear(rig: Rig) -> None:
    rig.connector.hooks.clear()


async def seen_by(rig: Rig, at: datetime) -> str:
    """The groups, of ``g`` and ``h``, whose member sees the item at ``at``."""
    asset_id, found = (await rig.asset("a"))[0], ""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        for group in "gh":
            subject = user("alice", rig.principal(group))
            decision = await evaluator.decide(
                conn,
                subject,
                scope(rig.source_id, principals=subject),
                asset_id,
                freshness=Freshness(30 * 86_400),
                clock=lambda: at,
            )
            found += group if decision.visible else ""
    return found


async def not_current(rig: Rig) -> list[dict[str, Any]]:
    """The counts of every run with a read that did not become current. Never "the last run": runs
    are listed by their start, and the clock steps back."""
    return [counts for _, _, counts in await rig.runs() if "evidence_not_current" in counts]


async def assert_hidden(rig: Rig, first: datetime, second: datetime, age: timedelta) -> None:
    """``unknown`` evidence, dated the later of T and the time the second read was used; nobody
    sees the item before T or after it."""
    assert await rig.current_evidence("a") == ("unknown", [])
    since = (await current(rig))[1]
    assert since == max(first, second + age)
    for at in (second + age, first - SECOND, first, first + SECOND, since, since + 3600 * SECOND):
        assert await seen_by(rig, at) == ""
    assert {status for _, status, _ in await rig.runs()} == {"succeeded"}


# --- criteria 1 and 2: the defect ---------------------------------------------------------------


async def narrowed_by_a_sync(
    rig: Rig, between: int, step: int, age: int
) -> tuple[datetime, datetime]:
    """T and the time of the second read, which found new content and a grant to ``h`` only."""
    first = await granted(rig)
    second = first + timedelta(seconds=between - step)
    rig.backend.change("a", b"two")
    grant(rig, "h")
    read_next(rig, second, timedelta(seconds=age))
    await rig.sync()
    clear(rig)
    return first, second


@pytest.mark.parametrize(("between", "step", "age"), CASES)
async def test_a_narrowing_read_after_a_step_back_hides_the_item(
    rig: Rig, caplog: pytest.LogCaptureFixture, between: int, step: int, age: int
) -> None:
    """Red on main. Mutations: drop the rule; act only when the current evidence is dated after
    the use of the read (the third to the sixth case); reverse the comparison; ``error``."""
    first, second = await narrowed_by_a_sync(rig, between, step, age)
    assert await rig.current_revision("a") == (revision_of(b"two"), "fetched")
    await assert_hidden(rig, first, second, timedelta(seconds=age))
    assert ("known", [rig.principal("h")], second) in await rig.evidence_rows("a")  # stored
    assert await not_current(rig) == [{"changed": 1, "fetched": 1, "evidence_not_current": 1}]
    assert "group/" not in caplog.text


@pytest.mark.parametrize("groups", [("h",), ()], ids=["another group", "nobody"])
async def test_a_reconcile_that_reads_a_narrowing_alone_hides_the_item(
    rig: Rig, groups: Sequence[str]
) -> None:
    """Red on main: the content is unchanged. Mutation: drop the rule."""
    first = await granted(rig)
    grant(rig, *groups)
    read_next(rig, first - 3595 * SECOND)
    await rig.reconcile()
    assert rig.connector.fetched == ["a"]  # by the first sync only
    await assert_hidden(rig, first, first - 3595 * SECOND, SECOND)


async def test_public_in_place_of_a_group_hides_the_item(rig: Rig) -> None:
    """Decision 2: principals are compared as strings."""
    first = await granted(rig)
    rig.backend.set_permissions("a", ["public"])
    read_next(rig, first - 60 * SECOND)
    await rig.reconcile()
    await assert_hidden(rig, first, first - 60 * SECOND, SECOND)


# --- criterion 3: recovery ----------------------------------------------------------------------


@pytest.mark.parametrize(("between", "step", "age"), CASES)
async def test_the_next_reconcile_after_the_hiding_row_shows_the_new_audience(
    rig: Rig, between: int, step: int, age: int
) -> None:
    """The hiding row can be later than T (the amendment of the work file): a read before it
    leaves the item hidden, one at its time does not. The content is not fetched again."""
    await narrowed_by_a_sync(rig, between, step, age)
    hidden_at = (await current(rig))[1]
    fetched = list(rig.connector.fetched)

    read_next(rig, hidden_at - MICROSECOND)
    await rig.reconcile()
    assert await seen_by(rig, hidden_at + 60 * SECOND) == ""

    read_next(rig, hidden_at)
    await rig.reconcile()
    assert (await current(rig))[1] == hidden_at
    assert await rig.current_evidence("a") == ("known", [rig.principal("h")])
    assert await seen_by(rig, hidden_at + 60 * SECOND) == "h"
    assert rig.connector.fetched == fetched


async def test_a_running_reconcile_does_not_take_the_item_for_hidden_by_a_failure(
    rig: Rig,
) -> None:
    """Its own, later read is for an item that a sync changed since the snapshot, so it only takes
    away (``docs/work/M12-100.md`` decision 7); the item is not counted ``left_hidden``, and the
    next reconcile gives it."""
    first = await granted(rig)

    async def between() -> None:
        grant(rig, "h")
        rig.backend.change("a", b"two")
        read_next(rig, first - 60 * SECOND)
        await rig.sync()
        clear(rig)
        assert await rig.current_evidence("a") == ("unknown", [])
        rig.clock.set(first + 60 * SECOND)

    await reconcile_between(rig, "permissions", between)
    assert not [counts for _, _, counts in await rig.runs() if "left_hidden" in counts]
    assert await seen_by(rig, first + 120 * SECOND) == ""
    await rig.reconcile()
    assert await seen_by(rig, first + 120 * SECOND) == "h"


# --- criterion 4: nothing lost ------------------------------------------------------------------


@pytest.mark.parametrize("groups", [("g",), ("h", "g")], ids=["the same", "more"])
async def test_a_read_that_confirms_the_grant_leaves_the_current_evidence(
    rig: Rig, groups: Sequence[str]
) -> None:
    """Mutations: hide on any difference; reverse or drop the comparison."""
    first = await granted(rig)
    before = await current(rig)
    rig.backend.change("a", b"two")
    grant(rig, *groups)
    read_next(rig, first - 60 * SECOND)
    await rig.sync()
    assert await current(rig) == before
    assert await not_current(rig) == [{"changed": 1, "fetched": 1, "evidence_not_current": 1}]
    assert await seen_by(rig, first + SECOND) == "g"


@pytest.mark.parametrize(
    ("failure", "status"), [(PermissionUnknown("no"), "unknown"), (RuntimeError("no"), "error")]
)
async def test_evidence_that_grants_nothing_stays_current(
    rig: Rig, failure: Exception, status: str
) -> None:
    """Mutation: replace a current row that is not ``known``."""
    rig.connector.fail_permissions["a"] = failure
    first = await granted(rig)
    before = await current(rig)
    assert await rig.current_evidence("a") == (status, [])
    rig.connector.fail_permissions.clear()
    read_next(rig, first - 60 * SECOND)
    await rig.reconcile()
    assert await current(rig) == before
    assert len(await rig.evidence_rows("a")) == 2  # the read is stored, and nothing else
    assert await seen_by(rig, first + SECOND) == ""


# --- criterion 5: a late report -----------------------------------------------------------------


async def test_a_late_report_does_not_undo_a_revocation(rig: Rig) -> None:
    first = await granted(rig)
    grant(rig)
    read_next(rig, first + 60 * SECOND)
    await rig.reconcile()
    revoked = await current(rig)
    grant(rig, "g")
    read_next(rig, first + 30 * SECOND)
    await rig.reconcile()
    assert await current(rig) == revoked
    assert await rig.current_evidence("a") == ("known", [])
    assert await seen_by(rig, first + 120 * SECOND) == ""


async def test_an_older_read_of_an_overlapping_reconcile_hides_until_the_next(rig: Rig) -> None:
    """The clock never steps back here. The sync changed the item, so the reconcile's read only
    takes away (``docs/work/M12-100.md`` decision 7): the two reads name nobody in common, and the
    item is hidden until the next reconcile. Mutation: record that read as it is."""
    first = await granted(rig)

    async def between() -> None:
        rig.backend.change("a", b"two")
        grant(rig, "h")
        await rig.sync()
        assert await rig.current_evidence("a") == ("known", [rig.principal("h")])

    await reconcile_between(rig, "permissions_read", between)
    runs = [counts for _, _, counts in await rig.runs()]
    assert [c["skipped_concurrent"] for c in runs if "skipped_concurrent" in c] == [1]
    assert await rig.current_evidence("a") == ("error", [])
    assert await seen_by(rig, first + 60 * SECOND) == ""
    await rig.reconcile()
    assert await seen_by(rig, first + 60 * SECOND) == "h"


async def test_an_overlapping_reconcile_with_the_same_principals_changes_nothing(rig: Rig) -> None:
    first = await granted(rig)
    seen: list[tuple[UUID, datetime]] = []

    async def between() -> None:
        rig.backend.change("a", b"two")
        await rig.sync()
        seen.append(await current(rig))

    await reconcile_between(rig, "permissions_read", between)
    assert [await current(rig)] == seen
    assert await seen_by(rig, first + 60 * SECOND) == "g"


# --- criterion 6: the boundary ------------------------------------------------------------------


async def test_a_read_dated_exactly_t_becomes_current_and_one_microsecond_before_hides(
    rig: Rig,
) -> None:
    first = await granted(rig)
    grant(rig, "h")
    read_next(rig, first)
    await rig.reconcile()
    assert (await current(rig))[1] == first
    assert await seen_by(rig, first) == "h"
    grant(rig, "g")
    read_next(rig, first - MICROSECOND, timedelta())
    await rig.reconcile()
    await assert_hidden(rig, first, first - MICROSECOND, timedelta())


# --- criterion 7: atomic ------------------------------------------------------------------------


async def test_a_failed_hiding_write_takes_the_item_back_and_the_failure_record_hides_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error comes from a monkeypatch; everything else is real PostgreSQL."""
    record_unreadable = evidence.record_unreadable

    async def failing(conn: Any, asset_id: UUID, status: str, now: datetime) -> Any:
        if status == "unknown":
            raise CatalogError("injected")
        return await record_unreadable(conn, asset_id, status, now)

    monkeypatch.setattr(evidence, "record_unreadable", failing)
    first, _ = await narrowed_by_a_sync(rig, *STEPPED)
    assert (revision_of(b"two"), "fetched", None) not in await rig.revisions("a")
    assert await rig.current_evidence("a") == ("error", [])
    assert [row[1] for row in await rig.evidence_rows("a")] == [[rig.principal("g")], []]
    assert [kind for kind, _ in await rig.changes("a")] == ["added", "failed"]
    assert await seen_by(rig, first + 60 * SECOND) == ""


@pytest.mark.parametrize("narrow_first", [True, False])
@pytest.mark.parametrize(
    ("wide", "narrow", "late"),
    [("g", "h", ("unknown", "")), ("gh", "h", ("known", "h")), ("g", "", ("known", ""))],
)
async def test_two_writers_at_once_never_leave_the_wider_grant(
    rig: Rig, wide: str, narrow: str, late: tuple[str, str], narrow_first: bool
) -> None:
    """The narrower read is dated last; the second writer waits for the first one's commit."""
    first = await granted(rig)
    asset_id = (await rig.asset("a"))[0]

    def read(groups: str, at: datetime) -> Read:
        return Read(KNOWN, at + SECOND, tuple(rig.principal(name) for name in groups), at)

    reads = [read(wide, first + 60 * SECOND), read(narrow, first + 90 * SECOND)]
    if narrow_first:
        reads.reverse()
    async with rig.pool.connection() as one, rig.pool.connection() as two:

        async def second_writer() -> None:
            async with two.transaction():
                await record_read(two, asset_id, reads[1], Counts())

        async with one.transaction():
            await record_read(one, asset_id, reads[0], Counts())
            waiting = asyncio.create_task(second_writer())
            async with asyncio.timeout(20):
                while not await rig.one(
                    "SELECT %s = ANY(pg_blocking_pids(%s))",
                    one.info.backend_pid,
                    two.info.backend_pid,
                ):
                    assert not waiting.done()
        await asyncio.wait_for(waiting, 20)
    status, groups = late if narrow_first else ("known", narrow)
    assert await rig.current_evidence("a") == (status, [rig.principal(g) for g in groups])
    assert await seen_by(rig, first + 120 * SECOND) == groups


@pytest.mark.parametrize(
    ("read", "held", "lacks"),
    [
        ((), (), False),
        (("a:group/g",), (), False),
        ((), ("a:group/g",), True),
        (("a:group/g",), ("a:group/g",), False),
        (("a:group/h", "a:group/g"), ("a:group/g",), False),
        (("a:group/h",), ("a:group/g",), True),
        (("a:group/g",), ("a:group/g", "a:group/h"), True),
        (("public",), ("a:group/g",), True),
        (("a:group/g",), ("public",), True),
        (("a:group/G",), ("a:group/g",), True),
    ],
)
async def test_the_comparison(read: tuple[str, ...], held: tuple[str, ...], lacks: bool) -> None:
    assert evidence.lacks_a_principal(read, held) is lacks
