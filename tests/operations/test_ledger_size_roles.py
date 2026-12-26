"""M12-94 criterion 2: a ``put`` as ``worker`` corrects the size of an adopted cut object. Without
the right on ``size`` every ``put`` still goes through. Real PostgreSQL, the fake store (the
ledger's statements are those of the S3 adapter); synthetic data only."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator

import psycopg
import pytest

from brain.operations.database_grants_policy import Role
from tests.extraction.job_support import World
from tests.operations.database_role_support import RoleSet, execute, granted_database, role_set

pytestmark = pytest.mark.anyio

DATA = b"synthetic line\n" * 10


@pytest.fixture
def roles() -> Iterator[tuple[RoleSet, str]]:
    with role_set() as made, granted_database(made) as url:
        yield made, url


async def adopted(owner: World, data: bytes) -> str:
    """The row that the bucket check gives a cut object."""
    content_hash = hashlib.sha256(data).hexdigest()
    await owner.execute(
        "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, 3, 'x/y')",
        content_hash,
    )
    return content_hash


async def size_of(owner: World, content_hash: str) -> int:
    ((size,),) = await owner.rows(
        "SELECT size FROM content_objects WHERE content_hash = %s", content_hash
    )
    return int(size)


async def test_the_worker_sets_the_size_of_a_healed_object(roles: tuple[RoleSet, str]) -> None:
    made, url = roles
    owner, worker = World(url), World(made.url(url, Role.WORKER))
    content_hash = await adopted(owner, DATA)

    await worker.store.put(DATA, "text/plain")

    assert await size_of(owner, content_hash) == len(DATA)


def change(made: RoleSet, url: str, statement: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        execute(conn, statement, made.role(Role.WORKER))


async def test_without_the_right_every_put_goes_through_and_the_size_stays(
    roles: tuple[RoleSet, str], caplog: pytest.LogCaptureFixture
) -> None:
    """Before ``database_roles apply``: the healing ``put`` leaves the size and says so, once."""
    made, url = roles
    owner, worker = World(url), World(made.url(url, Role.WORKER))
    change(made, url, "REVOKE UPDATE (size) ON content_objects FROM {}")
    content_hash = await adopted(owner, DATA)
    await owner.execute(
        "UPDATE content_objects SET stored_at = now() - interval '2 days' WHERE content_hash = %s",
        content_hash,
    )

    for _ in range(2):  # a new object, and one that is put again
        ref = await worker.store.put(b"other synthetic bytes", "text/plain")
    assert await size_of(owner, ref.content_hash) == ref.size
    assert not caplog.records
    await worker.store.put(DATA, "text/plain")

    assert await size_of(owner, content_hash) == 3
    young = (
        "SELECT stored_at > now() - interval '1 day' FROM content_objects WHERE content_hash = %s"
    )
    assert await owner.rows(young, content_hash) == [(True,)]
    (warned,) = caplog.records
    assert (warned.levelno, warned.getMessage()) == (logging.WARNING, "content_size_not_set")
    assert "fields" not in warned.__dict__

    change(made, url, "GRANT UPDATE (size) ON content_objects TO {}")
    await worker.store.put(DATA, "text/plain")

    assert await size_of(owner, content_hash) == len(DATA)


async def test_another_error_of_the_database_fails_the_put(roles: tuple[RoleSet, str]) -> None:
    """Only the missing right is set aside."""
    made, url = roles
    owner, worker = World(url), World(made.url(url, Role.WORKER))
    content_hash = await adopted(owner, DATA)
    await owner.execute(
        "CREATE FUNCTION synthetic_refusal() RETURNS trigger LANGUAGE plpgsql AS "
        "'BEGIN RAISE EXCEPTION ''synthetic''; END'"
    )
    await owner.execute(
        "CREATE TRIGGER synthetic_refusal BEFORE UPDATE OF size ON content_objects "
        "FOR EACH ROW EXECUTE FUNCTION synthetic_refusal()"
    )

    with pytest.raises(psycopg.errors.RaiseException):
        await worker.store.put(DATA, "text/plain")

    assert await size_of(owner, content_hash) == 3
