"""M12-94 criterion 2: a ``put`` as ``worker`` corrects the size of an adopted cut object. Without
the right on ``size`` every other ``put`` still goes through. Real PostgreSQL, the fake store (the
ledger's statements are those of the S3 adapter); synthetic data only."""

from __future__ import annotations

import hashlib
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


async def test_without_the_right_only_a_put_that_heals_fails(roles: tuple[RoleSet, str]) -> None:
    made, url = roles
    owner, worker = World(url), World(made.url(url, Role.WORKER))
    with psycopg.connect(url, autocommit=True) as conn:
        execute(conn, "REVOKE UPDATE (size) ON content_objects FROM {}", made.role(Role.WORKER))
    content_hash = await adopted(owner, DATA)

    for _ in range(2):  # a new object, and one that is put again
        ref = await worker.store.put(b"other synthetic bytes", "text/plain")
    assert await size_of(owner, ref.content_hash) == ref.size
    with pytest.raises(psycopg.errors.InsufficientPrivilege) as refused:
        await worker.store.put(DATA, "text/plain")

    assert content_hash not in str(refused.value)
    assert "synthetic line" not in str(refused.value)
    assert await size_of(owner, content_hash) == 3
