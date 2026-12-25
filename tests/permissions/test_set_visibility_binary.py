"""The facts of a set travel in binary form (M08-28 criterion 3): each has the value and the type
that it has as text, and one that cannot be read is raised. Real PostgreSQL; synthetic data only."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.abc import Buffer
from psycopg.adapt import Loader
from psycopg.pq import Format

from brain.permissions.permission_policy import Freshness
from brain.permissions.set_visibility import _Group, whole_sets
from tests.permissions.set_support import ALICE, NOW, OTHERS, TEAM, Item, add, scope
from tests.permissions.support import AConn, new_source

pytestmark = pytest.mark.anyio

SECOND = NOW - timedelta(minutes=30)
EPOCH_SECOND = Decimal(int(SECOND.timestamp()))
ODD = ("fake:team/läsare", "fake:team/日本語", 'fake:team/"{},\\')


class Kept:
    """The given connection, keeping each statement with its parameters and its cursor."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.sent: list[tuple[bytes, Any, dict[str, Any]]] = []
        self.formats: list[Format] = []

    async def execute(self, query: bytes, params: Any = None, **options: Any) -> Any:
        self.sent.append((query, params, options))
        cursor = await self.inner.execute(query, params, **options)
        self.formats.append(cursor.format)
        return cursor


async def as_sent_and_as_text(
    conn: AConn, source: UUID, sets: list[list[UUID]]
) -> tuple[dict[int, _Group], dict[int, _Group]]:
    """By place of the set, the group that its statement gives, sent as ``whole_sets`` sends it and
    with every parameter and result as text. Each set is one group."""
    kept: Any = Kept(conn)
    await whole_sets(
        kept,
        ALICE,
        scope(source, principals=ALICE),
        sets,
        freshness=Freshness(3600),
        clock=lambda: NOW,
    )
    ((query, params, options),) = kept.sent
    assert kept.formats == [Format.BINARY]
    assert (query.count(b"%b"), query.count(b"%s")) == (2, 0)
    binary = await (await conn.execute(query, params, **options)).fetchall()
    text = await (await conn.execute(query.replace(b"%b", b"%s"), params, prepare=False)).fetchall()
    found = [{row[0]: _Group(*row) for row in rows} for rows in (binary, text)]
    assert len(binary) == len(text) == len(found[0])
    return found[0], found[1]


def typed(value: object) -> object:
    """``value`` with its type, and a decimal with its digits."""
    if isinstance(value, Decimal):
        return Decimal, value.as_tuple()
    if isinstance(value, list):
        return list, [typed(one) for one in value]
    return type(value), value


async def test_each_fact_is_what_it_is_as_text(aconn: AConn) -> None:
    source, disabled = await new_source(aconn), await new_source(aconn, enabled=False)
    plain = Item(source, read_at=SECOND)
    microsecond = SECOND + timedelta(microseconds=1)
    items: dict[str, Item] = {
        "a whole second": plain,
        "a microsecond": replace(plain, read_at=microsecond),
        "infinity": replace(plain, read_at="infinity"),
        "minus infinity": replace(plain, read_at="-infinity"),
        "the last year": replace(plain, read_at="294276-12-31 23:59:59.999999+00"),
        "before year 1": replace(plain, read_at="4713-01-01 00:00:00+00 BC"),
        "before 1970": replace(plain, read_at="1969-12-31 23:59:59.999999+00"),
        "no evidence": replace(plain, status=None),
        "principals outside ASCII": replace(plain, principals=ODD),
        "no principals": replace(plain, principals=()),
        "unknown": replace(plain, status="unknown", principals=()),
        "deleted": replace(plain, deleted=True),
        "not fetched": replace(plain, revision="failed"),
        "no revision": replace(plain, revision=None),
        "a disabled source": replace(plain, source=disabled),
    }
    items = {name: replace(one, id=uuid4()) for name, one in items.items()}
    more = [replace(plain, id=uuid4(), read_at=microsecond) for _ in range(300)]
    await add(aconn, [*items.values(), *more])
    # The last set has two ends and more assets than one byte counts.
    sets = [*([one.id] for one in items.values()), [one.id for one in more]]
    sets[-1].append(items["a whole second"].id)
    binary, text = await as_sent_and_as_text(aconn, source, sets)
    assert set(binary) == set(text) == set(range(len(sets)))
    for place, group in binary.items():
        for name, value, other in zip(_Group._fields, group, text[place], strict=True):
            assert typed(value) == typed(other), (place, name)

    found = {name: binary[place] for place, name in enumerate(items)}
    assert found["a whole second"] == (
        *(0, source, "fake", True, False, True, "known", [TEAM], True, 1),
        *(EPOCH_SECOND, EPOCH_SECOND),
    )
    a_microsecond = EPOCH_SECOND + Decimal("0.000001")
    assert found["a microsecond"][-2:] == (a_microsecond, a_microsecond)
    assert found["infinity"].earliest == Decimal("Infinity")
    assert found["minus infinity"].latest == Decimal("-Infinity")
    assert found["principals outside ASCII"].principals == list(ODD)
    assert found["no principals"].principals == []
    nothing = found["no evidence"]
    assert (nothing.has_evidence, nothing.status, nothing.principals) == (False, None, None)
    assert (nothing.earliest, nothing.latest) == (None, None)
    last = binary[len(items)]
    assert (last.size, last.latest) == (301, EPOCH_SECOND + Decimal("0.000001"))
    assert last.earliest == EPOCH_SECOND


class Unreadable(Loader):
    """What a value of a form that the driver does not know would be."""

    format = Format.BINARY

    def load(self, data: Buffer) -> object:
        raise psycopg.DataError("made-up")


@pytest.mark.parametrize("kind", ["uuid", "numeric", "text", "bool", "int8"])
async def test_a_fact_that_cannot_be_read_is_raised(aconn: AConn, kind: str) -> None:
    """Never taken as not visible, for a set the caller may see and for one he may not."""
    source = await new_source(aconn)
    mine, hidden = Item(source, read_at=SECOND), Item(source, (OTHERS,), read_at=SECOND)
    await add(aconn, [mine, hidden])
    aconn.adapters.register_loader(kind, Unreadable)
    for one in (mine, hidden):
        with pytest.raises(psycopg.DataError, match="made-up"):
            await whole_sets(
                aconn,
                ALICE,
                scope(source, principals=ALICE),
                [[one.id]],
                freshness=Freshness(3600),
                clock=lambda: NOW,
            )
