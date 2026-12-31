"""M10-17 criterion 5: migration 0031 on a database with content. Who sees an item sees it after
as before; the rows of before name no text, so nobody gets an older text for them.

Real PostgreSQL on a throwaway database; synthetic rows.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.permissions.revision_facts import UNAVAILABLE, RevisionFacts, pinned
from brain.testing.postgres import MIGRATIONS
from tests.permissions.revision_support import ALICE, TEAM, add_revision, one
from tests.permissions.support import FRESHNESS, AConn, grant, new_asset, new_source, scope

pytestmark = pytest.mark.anyio

OWN = "0031_evidence_revision"


def _before(target: Path) -> Path:
    target.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem < OWN:
            shutil.copy(path, target / path.name)
    return target


async def _filled(conn: AConn, principals: list[str]) -> tuple[UUID, UUID]:
    source = await new_source(conn)
    asset = await new_asset(conn, source)
    for name in ("old", "new"):
        await add_revision(conn, asset, name)
        found = await one(
            conn,
            "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
            "VALUES (%s, 'known', %s, now() - interval '1 minute') RETURNING id",
            asset,
            principals,
        )
        await conn.execute(
            "UPDATE assets SET current_evidence_id = %s WHERE id = %s", (found[0], asset)
        )
    return source, asset


async def test_the_upgrade_changes_nothing_of_what_is_seen_now(
    empty_database_url: str, tmp_path: Path
) -> None:
    upgrade(_before(tmp_path / "before"), empty_database_url)
    async with await psycopg.AsyncConnection.connect(empty_database_url, autocommit=True) as conn:
        # Today's code fills the old schema: the column of a later migration is there meanwhile
        # (M12-106).
        await conn.execute("ALTER TABLE asset_revisions ADD COLUMN link_history text")
        filled = {who: await _filled(conn, [who]) for who in (TEAM, "fake:team/others")}
        await conn.execute("ALTER TABLE asset_revisions DROP COLUMN link_history")
    assert upgrade(MIGRATIONS, empty_database_url)[0] == OWN
    async with await psycopg.AsyncConnection.connect(empty_database_url, autocommit=True) as conn:
        assert await one(conn, "SELECT count(*), count(revision_id) FROM permission_evidence") == (
            4,
            0,
        )

        async def answers(who: str) -> list[object]:
            source, asset = filled[who]
            within = scope(source, principals=ALICE)
            return [
                await pinned(conn, ALICE, within, asset, name, freshness=FRESHNESS)
                for name in ("new", "old")
            ]

        assert await answers("fake:team/others") == [None, None]
        new, old = await answers(TEAM)
        assert isinstance(new, RevisionFacts)
        assert old is UNAVAILABLE
        asset = filled[TEAM][1]
        await grant(conn, asset, [TEAM])
        await add_revision(conn, asset, "next")
        await grant(conn, asset, [TEAM])
        assert isinstance((await answers(TEAM))[0], RevisionFacts)
