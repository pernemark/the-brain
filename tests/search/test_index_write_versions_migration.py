"""Migration 0027 on a database with entries of the release before it (M12-75 criterion 7), and the
first index job after it. Real PostgreSQL and OpenSearch, synthetic data."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.search import rebuild_support as r
from tests.search.support import World, bodies, lines

pytestmark = pytest.mark.anyio

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
NEW = "0027_index_write_versions"
OLD_SOURCE = (
    "INSERT INTO sources (name, connector_type, enabled) VALUES ('old', 'fake', true) RETURNING id"
)
OLD_ENTRY = (
    "INSERT INTO search_index_entries (asset_id, source_id, revision_id, link_outcome, "
    "extraction_id, evidence_id, meta_digest, terms_layout, index_name, chunks, reason, "
    "indexed_at) SELECT a.id, a.source_id, l.revision_id, l.outcome, l.extraction_id, "
    "a.current_evidence_id, "
    "sha256(convert_to('', 'UTF8') || '\\x00'::bytea || convert_to(a.path, 'UTF8')), "
    "'1:86400', 'old-index', 1, NULL, now() "
    "FROM assets a JOIN revision_extractions l ON l.revision_id = a.current_revision_id"
)

OLD_EVIDENCE = (
    "WITH made AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    "VALUES (%s, %s, %s, now() - %s) RETURNING asset_id, id) UPDATE assets a "
    "SET current_evidence_id = made.id FROM made WHERE a.id = made.asset_id "
    "RETURNING a.current_evidence_id"
)


class OldWorld(World):
    """Evidence as the release before stored it: ``evidence.record`` writes the column of 0031."""

    async def grant(
        self,
        asset: UUID,
        principals: tuple[str, ...],
        status: str = "known",
        age: timedelta = timedelta(seconds=5),
    ) -> UUID:
        ((made,),) = await self.rows(OLD_EVIDENCE, asset, status, list(principals), age)
        assert isinstance(made, UUID)
        return made


async def test_on_a_filled_database(tmp_path: Path) -> None:
    before = tmp_path / "migrations"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("[0-9]*.sql")):
        if path.stem < NEW:
            shutil.copy(path, before)
    with temporary_database(services.database_url(), migrate=False) as url:
        upgrade(before, url)
        world = OldWorld(url)
        # Not by `sources.upsert`: the code of today runs on the schema of today (0029, 0031) only.
        ((source,),) = await world.rows(OLD_SOURCE)
        # Today's ``extraction_store.insert`` names the column of 0032, and ``revisions.record``
        # that of 0035; both go again before the upgrade, which adds them.
        await world.execute("ALTER TABLE extractions ADD COLUMN pages_without_text integer")
        await world.execute("ALTER TABLE asset_revisions ADD COLUMN link_history text")
        assets = [await world.add(source, f"a-{n}", lines(f"text {n}")) for n in range(3)]
        await world.execute(OLD_ENTRY)
        entries = await world.entries()
        await world.execute("ALTER TABLE extractions DROP COLUMN pages_without_text")
        await world.execute("ALTER TABLE asset_revisions DROP COLUMN link_history")

        assert upgrade(MIGRATIONS, url)[0] == NEW
        assert await world.entries() == entries
        assert await world.rows("SELECT DISTINCT compared FROM search_index_entries") == [(False,)]
        sequence = (
            "SELECT start_value, increment_by, cache_size, cycle, last_value FROM pg_sequences "
            "WHERE sequencename = 'search_index_writes_seq'"
        )
        assert await world.rows(sequence) == [(1 << 20, 1 << 20, 1, False, None)]
        with pytest.raises(psycopg.errors.NotNullViolation):
            await world.execute("UPDATE search_index_entries SET compared = NULL")
        try:
            await world.run(source)
            for number, asset in enumerate(assets):
                assert bodies(await world.of(asset)) == [f"text {number}"]
            assert await world.rows("SELECT DISTINCT compared FROM search_index_entries") == [
                (True,)
            ]
            assert (await r.check(world)).state == "ok"
        finally:
            await world.drop_indexes()
