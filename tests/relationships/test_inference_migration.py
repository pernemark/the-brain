"""M09-9 criterion 1: the migration's CHECKs and cascades (on top of every earlier migration)."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.relationships.support import AConn, Doc, count, new_doc, new_source

pytestmark = pytest.mark.anyio

DIGEST = "0" * 64


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def vector(
    conn: AConn, doc: Doc, *, space: str = "emb1-x", dimension: int = 2, size: int = 8
) -> None:
    await conn.execute(
        "INSERT INTO relationship_vectors (revision_id, asset_id, space_key, dimension, vector, "
        "extraction_id) VALUES (%s, %s, %s, %s, %s, %s)",
        (doc.revision_id, doc.asset_id, space, dimension, b"\x00" * size, uuid4()),
    )


async def inference(conn: AConn, doc: Doc, *, space: str | None = None) -> None:
    await conn.execute(
        "INSERT INTO relationship_inferences (revision_id, asset_id, space_key, targets_digest, "
        "method_version) VALUES (%s, %s, %s, %s, 1)",
        (doc.revision_id, doc.asset_id, space, DIGEST),
    )


async def connected(url: str) -> AConn:
    return await psycopg.AsyncConnection.connect(url, autocommit=True)


@pytest.mark.parametrize("size", [0, 7, 9])
async def test_a_vector_of_the_wrong_length_is_refused(database: str, size: int) -> None:
    async with await connected(database) as conn:
        doc = await new_doc(conn, await new_source(conn))
        with pytest.raises(psycopg.errors.CheckViolation, match="relationship_vectors_length"):
            await vector(conn, doc, size=size)


@pytest.mark.parametrize("space", ["", "   "])
async def test_a_blank_space_key_is_refused(database: str, space: str) -> None:
    async with await connected(database) as conn:
        doc = await new_doc(conn, await new_source(conn))
        with pytest.raises(psycopg.errors.CheckViolation, match="space_key_form"):
            await vector(conn, doc, space=space)
        with pytest.raises(psycopg.errors.CheckViolation, match="space_key_form"):
            await inference(conn, doc, space=space)


async def test_deleting_a_revision_deletes_its_vector_and_inference_row(database: str) -> None:
    async with await connected(database) as conn:
        doc = await new_doc(conn, await new_source(conn))
        await vector(conn, doc)
        await inference(conn, doc)
        await conn.execute(
            "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (doc.asset_id,)
        )
        await conn.execute("DELETE FROM asset_revisions WHERE id = %s", (doc.revision_id,))
        where, params = "revision_id = %s", (doc.revision_id,)
        assert await count(conn, "relationship_vectors", where, params) == 0
        assert await count(conn, "relationship_inferences", where, params) == 0
