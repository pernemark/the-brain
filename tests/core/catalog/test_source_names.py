"""``brain.core.catalog.source_names`` (``docs/work/M13-20.md`` decision 1): the name by the id and
whether a name exists, without the settings. Real PostgreSQL, synthetic data."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import source_names
from tests.core.catalog.removal_support import AConn, open_connections

pytestmark = pytest.mark.anyio
NAMES = ("wiki", "a\nb\u202e\x7f", "\u6587\u66f8")


@pytest.fixture
async def conn(own_database_url: str) -> AsyncIterator[AConn]:
    async with open_connections(own_database_url, 1) as (opened,):
        yield opened


async def test_the_name_of_an_id_and_whether_a_name_exists(conn: AConn) -> None:
    ids: dict[str, UUID] = {}
    for name in NAMES:
        cursor = await conn.execute(
            "INSERT INTO sources (name, connector_type, config, enabled, removed_at) VALUES "
            "(%s, 'fake', ('{\"n\": ' || repeat('7', 5000) || '}')::jsonb, false, "
            "CASE WHEN %s THEN now() END) RETURNING id",
            (name, name == "wiki"),
        )
        row = await cursor.fetchone()
        assert row is not None
        ids[name] = row[0]
    for name, source_id in ids.items():
        assert await source_names.name_of(conn, source_id) == name
        assert await source_names.exists(conn, name) is True
    assert await source_names.name_of(conn, uuid4()) is None
    for name in ("", "Wiki", "wiki ", "%", "w_ki"):
        assert await source_names.exists(conn, name) is False
