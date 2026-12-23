"""M09-13 criterion 7: migration 0021 applies on rows, deletes none and makes the index."""

from __future__ import annotations

import shutil
from pathlib import Path

import psycopg
import pytest

from brain.core.migrate import upgrade
from tests.relationships.support import new_doc, new_source

pytestmark = pytest.mark.anyio

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
NUMBER = 21


def copy_up_to(target: Path, last: int) -> Path:
    target.mkdir(exist_ok=True)
    for path in MIGRATIONS.glob("*.sql"):
        if int(path.name[:4]) <= last:
            shutil.copy(path, target / path.name)
    return target


async def test_the_migration_keeps_every_row(empty_database_url: str, tmp_path: Path) -> None:
    stage = copy_up_to(tmp_path / "migrations", NUMBER - 1)
    upgrade(stage, empty_database_url)
    query = "SELECT * FROM relationship_inferences ORDER BY revision_id"
    async with await psycopg.AsyncConnection.connect(empty_database_url, autocommit=True) as conn:
        source = await new_source(conn)
        for _ in range(2):
            doc = await new_doc(conn, source)
            await conn.execute(
                "INSERT INTO relationship_inferences (revision_id, asset_id, targets_digest, "
                "method_version) VALUES (%s, %s, %s, 1)",
                (doc.revision_id, doc.asset_id, "0" * 64),
            )
        before = await (await conn.execute(query)).fetchall()
        assert len(before) == 2
        applied = upgrade(copy_up_to(stage, NUMBER), empty_database_url)
        assert len(applied) == 1
        assert await (await conn.execute(query)).fetchall() == before
        cursor = await conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'relationship_inferences_asset_idx'"
        )
        ((definition,),) = await cursor.fetchall()
        assert definition.endswith("(asset_id)")
