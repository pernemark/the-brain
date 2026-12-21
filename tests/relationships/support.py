"""Synthetic fixtures for the relationship tests: assets, revisions and claims (real database)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.extraction.anchors import LineAnchor, SectionAnchor
from brain.relationships.claims import Claim, RevisionRef

AConn = psycopg.AsyncConnection[Any]


@dataclass(frozen=True)
class Doc:
    """A synthetic asset and its current revision."""

    asset_id: UUID
    revision_id: UUID

    @property
    def ref(self) -> RevisionRef:
        return RevisionRef(self.asset_id, self.revision_id)


async def scalar(conn: AConn, query: str, params: tuple[Any, ...] = ()) -> Any:
    cursor = await conn.execute(query.encode(), params)
    row = await cursor.fetchone()
    assert row is not None
    return row[0]


async def new_source(conn: AConn) -> UUID:
    return UUID(
        str(
            await scalar(
                conn,
                "INSERT INTO sources (connector_type, name) VALUES ('fake', %s) RETURNING id",
                (f"source-{uuid4()}",),
            )
        )
    )


async def new_revision(
    conn: AConn, asset_id: UUID, *, status: str = "fetched", current: bool = True
) -> UUID:
    """A new revision of the asset (``fetched`` or another status), made current by default."""
    label = f"r-{uuid4()}"
    digest = hashlib.sha256(label.encode()).hexdigest() if status == "fetched" else None
    revision_id = UUID(
        str(
            await scalar(
                conn,
                "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, "
                "crawl_status, reason) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (asset_id, label, digest, status, None if digest else "synthetic"),
            )
        )
    )
    if current:
        await conn.execute(
            "UPDATE assets SET current_revision_id = %s WHERE id = %s", (revision_id, asset_id)
        )
    return revision_id


async def new_doc(conn: AConn, source_id: UUID) -> Doc:
    asset_id = UUID(
        str(
            await scalar(
                conn,
                "INSERT INTO assets (source_id, external_id, path) VALUES (%s, %s, 'a.md') "
                "RETURNING id",
                (source_id, f"x-{uuid4()}"),
            )
        )
    )
    return Doc(asset_id, await new_revision(conn, asset_id))


async def delete_asset(conn: AConn, asset_id: UUID) -> None:
    await conn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (asset_id,))


def claim(
    subject: UUID,
    key: str = "url:example.test/a",
    *,
    predicate: str = "links_to",
    method: str = "link",
    line: int = 1,
    obj: UUID | None = None,
    qualifier: str | None = None,
    score: float | None = None,
) -> Claim:
    if method in ("embedding", "co_reference") and score is None:
        score = 0.5
    return Claim(subject, predicate, key, obj, LineAnchor(line, line), method, qualifier, score)


def section_claim(subject: UUID, key: str, path: tuple[int, ...] = (1,)) -> Claim:
    return Claim(subject, "links_to", key, None, SectionAnchor(path), "link")


async def count(conn: AConn, table: str, where: str = "true", params: tuple[Any, ...] = ()) -> int:
    return int(await scalar(conn, f"SELECT count(*) FROM {table} WHERE {where}", params))
