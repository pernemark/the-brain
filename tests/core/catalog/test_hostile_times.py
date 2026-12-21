"""The catalog stores only stdlib UTC times (Security S2 of PR #42): ``evidence.record`` and
``RevisionInput`` run ``to_utc``, so a time whose ``tzinfo`` (or its class) is foreign code is
refused with :class:`InvalidInput` before anything is written, and that code is never called.
Exact ``str`` statuses too: a subclass's ``__eq__`` is never asked. Synthetic values only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import assets, evidence
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import past, sha
from tests.core.hostile_times import CANARY, FOREIGN, calls, foreign_times

pytestmark = pytest.mark.anyio


class EqualsAnything(str):
    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


async def count(conn: AConn, query: str, *params: Any) -> int:
    cursor = await conn.execute(query.encode(), params)
    row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture
async def asset_id(aconn: AConn, source_id: UUID) -> UUID:
    result = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "added",
            "c1",
            path="docs/a.md",
            revision=RevisionInput("rev-1", content_hash=sha("rev-1")),
        ),
    )
    assert result.asset_id is not None
    return result.asset_id


async def nothing_recorded(conn: AConn, asset_id: UUID) -> None:
    query = "SELECT count(*) FROM permission_evidence WHERE asset_id = %s"
    assert await count(conn, query, asset_id) == 0
    assert await assets.current_evidence_id(conn, asset_id) is None


@pytest.mark.parametrize("case", FOREIGN)
async def test_evidence_refuses_a_foreign_read_at_without_calling_it(
    aconn: AConn, asset_id: UUID, case: str
) -> None:
    value, tz = foreign_times()[case]
    with pytest.raises(InvalidInput) as info:
        await evidence.record(aconn, asset_id, "known", ["public"], value)
    assert str(info.value) == "read_at must be timezone-aware"
    assert info.value.__context__ is None
    assert CANARY not in repr(info.value)
    assert calls(tz) == 0
    await nothing_recorded(aconn, asset_id)


async def test_evidence_stores_a_stdlib_utc_read_at(aconn: AConn, asset_id: UUID) -> None:
    when = (datetime.now(UTC) - timedelta(hours=1)).astimezone(timezone(timedelta(hours=5)))
    await evidence.record(aconn, asset_id, "known", ["public"], when)
    cursor = await aconn.execute(
        b"SELECT read_at FROM permission_evidence WHERE asset_id = %s", (asset_id,)
    )
    [(stored,)] = await cursor.fetchall()
    assert stored == when


async def test_evidence_refuses_a_status_that_equals_anything(aconn: AConn, asset_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        await evidence.record(aconn, asset_id, EqualsAnything("granted"), [], past())
    await nothing_recorded(aconn, asset_id)


@pytest.mark.parametrize("case", FOREIGN)
async def test_a_revision_refuses_a_foreign_fetched_at_without_calling_it(case: str) -> None:
    value, tz = foreign_times()[case]
    with pytest.raises(InvalidInput) as info:
        RevisionInput("rev-2", content_hash=sha("rev-2"), fetched_at=value)
    assert str(info.value) == "fetched_at must be timezone-aware"
    assert calls(tz) == 0


async def test_a_revision_keeps_a_new_utc_fetched_at(aconn: AConn, source_id: UUID) -> None:
    plus_two = datetime(2026, 1, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    revision = RevisionInput("rev-1", content_hash=sha("rev-1"), fetched_at=plus_two)
    assert revision.fetched_at == plus_two
    assert revision.fetched_at is not None
    assert revision.fetched_at.tzinfo is UTC
    result = await assets.apply_change(
        aconn, Change(source_id, "doc-9", "added", "c9", path="d.md", revision=revision)
    )
    cursor = await aconn.execute(
        b"SELECT fetched_at FROM asset_revisions WHERE id = %s", (result.revision_id,)
    )
    [(stored,)] = await cursor.fetchall()
    assert stored == plus_two


def test_a_revision_refuses_a_crawl_status_that_equals_anything() -> None:
    with pytest.raises(InvalidInput):
        RevisionInput("rev-2", crawl_status=EqualsAnything("bogus"), content_hash=sha("rev-2"))
