"""M07-13 criterion 9: the ``extract`` job as ``worker``, the purge and the bucket check as
``purge`` work with their rights on ``extraction_parts``, and without any one of them they do not;
``api`` may read its columns and change nothing (M10-15). Real PostgreSQL, the fake
store. All content is synthetic."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from brain.core import content_check, content_purge
from brain.core.content_store import object_key
from brain.extraction import parts_calc
from brain.operations.database_grants_policy import Role
from tests.extraction.job_support import CountingStore, World
from tests.extraction.parts_support import pages, stored
from tests.operations.database_role_support import RoleSet, execute, granted_database, role_set

pytestmark = pytest.mark.anyio


@dataclass
class Place:
    roles: RoleSet
    url: str
    owner: World
    source: UUID

    def as_role(self, role: Role) -> World:
        """A world that connects as ``role``, over the owner's objects."""
        made = World(self.roles.url(self.url, role))
        made.store = CountingStore(made.connect)
        made.store._objects = self.owner.store._objects
        return made

    def change(self, verb: str, privilege: str, role: Role) -> None:
        end = "TO" if verb == "GRANT" else "FROM"
        with psycopg.connect(self.url, autocommit=True) as conn:
            execute(
                conn, f"{verb} {privilege} ON extraction_parts {end} {{}}", self.roles.role(role)
            )

    async def extract(self) -> None:
        await self.owner.execute("DELETE FROM extraction_parts")
        await self.as_role(Role.WORKER).run(self.source)

    async def purge(self) -> None:
        world = self.as_role(Role.PURGE)
        async with world.connect() as conn:
            await conn.set_autocommit(True)
            await content_purge.purge_blobs(
                conn, world.store, datetime.now(UTC) - timedelta(days=1)
            )

    async def check(self) -> None:
        """The bucket check over an old row whose object is gone, so that it asks who named it."""
        await self.owner.execute("UPDATE content_objects SET stored_at = now() - interval '2 days'")
        ((part,),) = await self.owner.rows(
            "SELECT part_hash FROM extraction_parts ORDER BY kind, position LIMIT 1"
        )
        self.owner.store._objects.pop(object_key(part), None)
        world = self.as_role(Role.PURGE)
        async with world.connect() as conn:
            await conn.set_autocommit(True)
            report = await content_check.check(
                conn, world.store, allow_missing=True, allow_unknown=True
            )
        assert report.counts.shown()["lost_results"] == 1


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parts_calc, "PARTS_FROM_BYTES", 0)


@pytest.fixture
def roles() -> Iterator[tuple[RoleSet, str]]:
    with role_set() as made, granted_database(made) as url:
        yield made, url


async def place_of(made: RoleSet, url: str) -> Place:
    owner = World(url)
    one = await stored(owner, pages("alpha"), selection="")
    return Place(made, url, owner, one.source)


async def refused(work: Callable[[], Awaitable[None]]) -> bool:
    try:
        await work()
    except psycopg.errors.InsufficientPrivilege:
        return True
    return False


@pytest.mark.parametrize(
    ("role", "privilege"),
    [(Role.WORKER, "SELECT"), (Role.WORKER, "INSERT"), (Role.WORKER, "DELETE")],
)
async def test_the_extract_job_needs_each_right_of_the_worker(
    roles: tuple[RoleSet, str], small: None, role: Role, privilege: str
) -> None:
    place = await place_of(*roles)
    await place.extract()
    assert await place.owner.rows("SELECT 1 FROM extraction_parts")
    place.change("REVOKE", privilege, role)
    assert await refused(place.extract)
    assert await place.owner.rows("SELECT 1 FROM extraction_parts") == []
    place.change("GRANT", privilege, role)
    await place.extract()
    assert await place.owner.rows("SELECT 1 FROM extraction_parts")


@pytest.mark.parametrize("work", ["purge", "check"])
async def test_the_purge_and_the_bucket_check_need_their_right_to_read(
    roles: tuple[RoleSet, str], small: None, work: str
) -> None:
    place = await place_of(*roles)
    await place.extract()
    run = place.purge if work == "purge" else place.check
    place.change("REVOKE", "SELECT", Role.PURGE)
    assert await refused(run)
    place.change("GRANT", "SELECT", Role.PURGE)
    await run()


async def test_a_record_takes_its_rows_without_a_right_of_the_purge(
    roles: tuple[RoleSet, str], small: None
) -> None:
    place = await place_of(*roles)
    await place.extract()
    await place.owner.execute("DELETE FROM revision_extractions")
    async with place.as_role(Role.PURGE).connect() as conn:
        await conn.execute("DELETE FROM extractions")
    assert await place.owner.rows("SELECT 1 FROM extraction_parts") == []


@pytest.mark.parametrize("statement", ["INSERT", "UPDATE", "DELETE", "a later column"])
async def test_the_api_reads_the_columns_there_are_and_changes_nothing(
    roles: tuple[RoleSet, str], statement: str
) -> None:
    """M10-15 decision 7: the reader's columns, by name. That each is needed is held by
    ``test_role_minimum.py``."""
    made, url = roles
    query = {
        "a later column": "SELECT later FROM extraction_parts",
        "INSERT": "INSERT INTO extraction_parts SELECT * FROM extraction_parts",
        "UPDATE": "UPDATE extraction_parts SET position = 1",
        "DELETE": "DELETE FROM extraction_parts",
    }[statement]
    with psycopg.connect(url, autocommit=True) as owner:
        owner.execute("ALTER TABLE extraction_parts ADD COLUMN later text")
    async with await psycopg.AsyncConnection.connect(
        made.url(url, Role.API), autocommit=True
    ) as conn:
        await conn.execute(
            "SELECT extraction_id, kind, position, format, part_hash FROM extraction_parts"
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(query.encode())
