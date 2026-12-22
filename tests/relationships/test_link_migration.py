"""M09-8 criterion 1: the ``relationship_links`` table."""

from uuid import uuid4

import psycopg
import pytest

from tests.relationships.support import AConn, Doc, count, new_doc

pytestmark = pytest.mark.anyio

GOOD = {
    "location_digest": "a" * 64,
    "keys_digest": "b" * 64,
    "method_version": 1,
    "file_parser": "maven",
    "refused": "dtd",
    "truncated": False,
}


async def insert(conn: AConn, doc: Doc, **changes: object) -> None:
    values = {"revision_id": doc.revision_id, "asset_id": doc.asset_id, **GOOD, **changes}
    columns = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    await conn.execute(
        f"INSERT INTO relationship_links ({columns}) VALUES ({marks})".encode(),
        tuple(values.values()),
    )


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("location_digest", "A" * 64),
        ("keys_digest", "b" * 63),
        ("method_version", 0),
        ("file_parser", "scip"),
        ("refused", "Not A Code"),
        ("file_parser", None),
    ],
)
async def test_each_check_refuses(
    aconn: AConn, source_id: object, column: str, value: object
) -> None:
    doc = await new_doc(aconn, source_id)  # type: ignore[arg-type]
    await insert(aconn, doc)
    await aconn.execute("DELETE FROM relationship_links")
    with pytest.raises(psycopg.errors.CheckViolation):
        await insert(aconn, doc, **{column: value})


async def test_deleting_a_revision_deletes_its_row(aconn: AConn, source_id: object) -> None:
    doc = await new_doc(aconn, source_id)  # type: ignore[arg-type]
    await insert(aconn, doc, extraction_id=uuid4())
    await aconn.execute(
        "UPDATE assets SET current_revision_id = NULL WHERE id = %s", (doc.asset_id,)
    )
    await aconn.execute("DELETE FROM asset_revisions WHERE id = %s", (doc.revision_id,))
    assert await count(aconn, "relationship_links") == 0
