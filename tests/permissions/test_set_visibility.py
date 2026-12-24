"""``brain.permissions.set_visibility`` (M08-16 criteria 2 to 4 and 10): the ends of the interval,
the shared text of the facts, the arguments and the errors. Real PostgreSQL; synthetic data only."""

from __future__ import annotations

import dataclasses
import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.permissions import evaluator, permission_policy, set_visibility
from brain.permissions.evaluator import FACTS_FROM
from brain.permissions.permission_policy import AssetFacts, Freshness
from brain.permissions.set_visibility import whole_sets
from brain.testing.postgres import MIGRATIONS
from tests.permissions import set_support as s
from tests.permissions.set_support import ALICE, NOW, OTHERS, TEAM, Item
from tests.permissions.support import AConn, new_source, user

pytestmark = pytest.mark.anyio

HOUR = Freshness(3600)
MID = NOW - timedelta(minutes=30)


@pytest.fixture
async def source(aconn: AConn) -> UUID:
    return await new_source(aconn)


async def ask(
    conn: Any, source: UUID, *sets: Any, freshness: Freshness = HOUR, now: datetime = NOW
) -> frozenset[int]:
    scope = s.scope(source, principals=ALICE)
    return await whole_sets(conn, ALICE, scope, sets, freshness=freshness, clock=lambda: now)


async def written(conn: AConn, *sets: list[Item]) -> list[list[UUID]]:
    await s.add(conn, [one for items in sets for one in items])
    return [[one.id for one in items] for items in sets]


def at(source: UUID, *times: datetime | str) -> list[Item]:
    """Assets with equal facts but their ``read_at``: one group."""
    return [Item(source, read_at=time) for time in times]


# --- criterion 2: the ends of the interval -------------------------------------------------------

TIMES: dict[str, tuple[datetime, bool]] = {
    "one window old": (NOW - s.HOUR, False),
    "one microsecond younger": (NOW - s.HOUR + s.MICROSECOND, True),
    "now": (NOW, True),
    "one microsecond after now": (NOW + s.MICROSECOND, False),
}


@pytest.mark.parametrize("case", TIMES)
async def test_the_ends_of_the_interval(aconn: AConn, source: UUID, case: str) -> None:
    time, visible = TIMES[case]
    fresh, stale = [MID, MID + s.MINUTE], [NOW - 2 * s.HOUR, NOW - 3 * s.HOUR]
    sets = await written(
        aconn,
        at(source, *fresh),
        at(source, time),
        at(source, *fresh, time),
        at(source, *stale, time),
        at(source, NOW + s.HOUR, time),
    )
    expected = {0, 1, 2} if visible else {0}
    assert await ask(aconn, source, *sets) == expected


@pytest.mark.parametrize("case", TIMES)
async def test_a_window_of_zero_shows_nothing(aconn: AConn, source: UUID, case: str) -> None:
    sets = await written(aconn, at(source, TIMES[case][0]), at(source, MID, TIMES[case][0]))
    assert await ask(aconn, source, *sets, freshness=Freshness(0)) == set()


# What ``timestamptz`` holds and ``datetime`` does not.
NO_DATETIME = {
    "infinity": "infinity",
    "minus infinity": "-infinity",
    "first year after 9999": "10000-01-01 00:00:00+00",
    "last year": "294276-12-31 00:00:00+00",
    "before year 1": "4713-01-01 00:00:00+00 BC",
}


@pytest.mark.parametrize("case", NO_DATETIME)
@pytest.mark.parametrize("zone", ["UTC", "Asia/Tokyo"])
async def test_a_time_that_no_datetime_holds_hides_its_own_set_only(
    aconn: AConn, source: UUID, case: str, zone: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Beside fresh assets with equal principals, so in one group with them."""
    caplog.set_level(logging.DEBUG)
    odd = NO_DATETIME[case]
    sets = await written(
        aconn, at(source, MID, NOW), at(source, MID, odd, NOW), at(source, odd), at(source, MID)
    )
    await aconn.execute(f"SET TIME ZONE '{zone}'".encode())
    assert await ask(aconn, source, *sets) == {0, 3}
    assert [record for record in caplog.records if record.name.startswith("brain")] == []


async def test_both_ends_that_no_datetime_holds(aconn: AConn, source: UUID) -> None:
    odd = at(source, "-infinity", MID, "infinity")
    sets = await written(aconn, odd, at(source, MID))
    assert await ask(aconn, source, *sets) == {1}


# --- criterion 3: the facts cannot drift ---------------------------------------------------------


class Recording:
    """The given connection, keeping the statements sent through it."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.sent: list[str] = []
        self.sizes: list[int] = []

    async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        self.sent.append(query.decode())
        self.sizes.append(len(params[-1]))
        return await self.inner.execute(query, params, **options)


async def test_both_statements_read_the_shared_text(aconn: AConn, source: UUID) -> None:
    ((asset,),) = await written(aconn, at(source, MID))
    conn: Any = Recording(aconn)
    scope = s.scope(source, principals=ALICE)
    await evaluator.decide(conn, ALICE, scope, asset, freshness=HOUR)
    await evaluator.visible(conn, ALICE, scope, [asset], freshness=HOUR)
    assert await ask(conn, source, [asset]) == {0}
    assert len(conn.sent) == 3
    assert all(statement.count(FACTS_FROM) == 1 for statement in conn.sent)
    # Neither names a table of the rule beside the shared text.
    for statement in conn.sent:
        rest = statement.replace(FACTS_FROM, "")
        assert not any(name in rest for name in ("collections", "sources", "permission_evidence"))


def test_every_fact_of_the_rule_is_grouped_or_named_here() -> None:
    """A fact added to the rule fails here until ``whole_sets`` handles it: either a group has one
    value of it, or, like these three, it may differ within a group."""
    grouped = {
        "source_id": "source_id",
        "connector_type": "connector_type",
        "source_enabled": "enabled",
        "deleted": "deleted",
        "status": "status",
        "principals": "principals",
    }
    differ = {"asset_id", "evidence_id", "read_at"}
    assert {field.name for field in dataclasses.fields(AssetFacts)} == {*grouped, *differ}
    assert set(grouped.values()) <= set(set_visibility._Group._fields)


async def test_the_source_and_the_principals_are_part_of_a_group(aconn: AConn) -> None:
    """One other asset, equal but for its source or its principals, on either side of the visible
    one in any order PostgreSQL could choose from."""
    low, middle, high = sorted([await new_source(aconn) for _ in range(3)])
    visible = Item(middle, read_at=MID)
    others = [
        dataclasses.replace(visible, id=uuid4()),
        dataclasses.replace(visible, id=uuid4(), source=low),
        dataclasses.replace(visible, id=uuid4(), source=high),
        dataclasses.replace(visible, id=uuid4(), principals=("fake:team/a",)),
        dataclasses.replace(visible, id=uuid4(), principals=("fake:team/z",)),
    ]
    await s.add(aconn, [visible, *others])
    assert await ask(aconn, middle, *([visible.id, one.id] for one in others)) == {0}


async def test_the_status_is_part_of_a_group(empty_database_url: str) -> None:
    """The catalog allows principals with ``known`` only, so no row it accepts can show this. Here
    the check is dropped, in a database of the test's own."""
    upgrade(MIGRATIONS, empty_database_url)
    async with await psycopg.AsyncConnection.connect(empty_database_url, autocommit=True) as conn:
        await conn.execute(
            b"ALTER TABLE permission_evidence "
            b"DROP CONSTRAINT permission_evidence_principals_only_when_known"
        )
        source = await new_source(conn)
        known = Item(source, read_at=MID)
        sets = await written(
            conn,
            [known, Item(source, read_at=MID)],
            *(
                [Item(source, read_at=MID), Item(source, status=status, read_at=MID)]
                for status in ("unknown", "error")
            ),
        )
        assert await ask(conn, source, *sets) == {0}


# --- criterion 4: arguments and errors -----------------------------------------------------------


class Unused:
    """A connection on which any use fails."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError("the connection was used")


async def test_refused_arguments_give_the_empty_answer_without_a_read(source: UUID) -> None:
    """Who asks decides that, never what the sets hold."""
    conn: Any = Unused()
    scope, sets = s.scope(source, principals=ALICE), [[uuid4()]]
    odd: Any = object()
    for subject, asked in (
        (user("bob", OTHERS), scope),  # not the scope's principals
        (ALICE, s.scope(source)),
        (odd, scope),
        (ALICE, odd),
        (ALICE, s.scope(principals=ALICE)),  # no sources
    ):
        assert await whole_sets(conn, subject, asked, sets, freshness=HOUR) == frozenset()


async def test_nothing_to_decide_is_one_statement_over_nothing(aconn: AConn, source: UUID) -> None:
    """The same statement as for one set, so that a table that cannot be read fails both (M08-24
    decision 5)."""
    nothing: list[Any] = [[], [[]], [[str(uuid4())]], [[uuid4(), None]]]
    conn: Any = Recording(aconn)
    for given in [*nothing, [[uuid4()]]]:
        assert await ask(conn, source, *given) == frozenset()
    assert conn.sizes == [0] * len(nothing) + [1]
    assert len(set(conn.sent)) == 1


async def test_what_makes_a_set_not_whole(aconn: AConn, source: UUID) -> None:
    ((one, two, three),) = await written(aconn, at(source, MID, NOW, MID))

    class Subclass(UUID):
        pass

    sets: list[Any] = [
        [one, two],
        [],
        [one, uuid4()],
        [uuid4()],
        [one, str(two)],
        [one, None],
        [one, Subclass(str(two))],
        (one, two, one),  # an id twice in a set, and in several
        [three, three],
        [three],
    ]
    assert await ask(aconn, source, *sets) == {0, 7, 8, 9}


async def test_an_id_twice_does_not_stand_in_for_another(aconn: AConn, source: UUID) -> None:
    hidden = Item(source, (OTHERS,), read_at=MID)
    ((one, other),) = await written(aconn, [Item(source, read_at=MID), hidden])
    assert await ask(aconn, source, [one, one, other], [one, one], [one, uuid4()]) == {1}


async def test_a_failing_query_raises(aconn: AConn, source: UUID) -> None:
    ((one,),) = await written(aconn, at(source, MID))
    async with aconn.transaction(force_rollback=True):
        await aconn.execute(b"ALTER TABLE permission_evidence RENAME COLUMN read_at TO gone")
        with pytest.raises(psycopg.errors.UndefinedColumn):
            await ask(aconn, source, [one])
    assert await ask(aconn, source, [one]) == {0}


async def test_a_failure_while_a_group_is_decided_hides_its_set_only(
    aconn: AConn, source: UUID, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    marked = Item(source, (TEAM, "fake:team/mark"), read_at=MID)
    sets = await written(aconn, at(source, MID), [Item(source, read_at=MID), marked])
    decide = permission_policy.decide

    def failing(subject: Any, scope: Any, facts: AssetFacts, now: Any, **values: Any) -> Any:
        if facts.principals == marked.principals:
            raise RuntimeError("LEAK-CANARY")
        return decide(subject, scope, facts, now, **values)

    monkeypatch.setattr(permission_policy, "decide", failing)
    assert await ask(aconn, source, *sets) == {0}
    assert "LEAK-CANARY" not in caplog.text


async def test_the_clock_is_read_once_after_the_rows(aconn: AConn, source: UUID) -> None:
    sets = await written(aconn, at(source, MID), [Item(source, ("public",), read_at=MID)])
    conn: Any = Recording(aconn)
    read: list[int] = []

    def clock() -> datetime:
        read.append(len(conn.sent))
        return NOW

    scope = s.scope(source, principals=ALICE)
    assert await whole_sets(conn, ALICE, scope, sets, freshness=HOUR, clock=clock) == {0, 1}
    assert read == [1]


async def test_no_statement_has_more_ids_than_a_piece(
    aconn: AConn, source: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A set that spans pieces is whole only when all of it is visible, and the clock is read after
    the last piece."""
    monkeypatch.setattr(set_visibility, "MAX_IDS", 3)
    hidden = Item(source, (OTHERS,), read_at=MID)
    sets = await written(aconn, at(source, *[MID] * 5), [*at(source, *[MID] * 4), hidden])
    conn: Any = Recording(aconn)
    read: list[int] = []

    def clock() -> datetime:
        read.append(len(conn.sent))
        return NOW

    scope = s.scope(source, principals=ALICE)
    assert await whole_sets(conn, ALICE, scope, sets, freshness=HOUR, clock=clock) == {0}
    assert conn.sizes == [3, 3, 3, 1]
    assert read == [4]


async def test_the_answer_holds_at_the_time_of_the_call(aconn: AConn, source: UUID) -> None:
    """No clock given: the real one, and nothing is kept between two calls."""
    ((one,),) = await written(aconn, [Item(source, read_at="now")])
    scope = s.scope(source, principals=ALICE)
    assert await whole_sets(aconn, ALICE, scope, [[one]], freshness=HOUR) == {0}
    await aconn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (one,))
    assert await whole_sets(aconn, ALICE, scope, [[one]], freshness=HOUR) == set()
