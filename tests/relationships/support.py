"""Synthetic fixtures for the relationship tests: assets, revisions and claims (real database)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core.catalog import evidence, sources
from brain.core.principals import Subject, parse_principal
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import LineAnchor, SectionAnchor
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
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


# ---- M09-10: permission worlds for the traversal (synthetic subjects, principals and markers) ----

WINDOW = 86_400
FRESHNESS = Freshness(WINDOW)
READERS = "github:team/readers"
EDITORS = "github:team/editors"
# alice holds readers; tom holds readers and editors. Nobody holds anything else.
ALICE = Subject("user", "alice", [parse_principal(READERS)])
TOM = Subject("user", "tom", [parse_principal(READERS), parse_principal(EDITORS)])


def scope_for(subject: Subject, *source_ids: UUID) -> EffectiveScope:
    return EffectiveScope(frozenset(source_ids), subject.principals, narrowed=False)


def serialise(value: Any) -> str:
    """Every field of a result as JSON (never its ``repr``, which hides them)."""
    return json.dumps(dataclasses.asdict(value), default=str, sort_keys=True)


class CountingConnection:
    """The given connection, counting the statements sent through it."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.statements = 0

    async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        self.statements += 1
        return await self.inner.execute(query, params, **options)


async def new_enabled_source(conn: AConn, *, enabled: bool = True) -> UUID:
    created = await sources.upsert(
        conn, name=f"source-{uuid4()}", connector_type="fake", enabled=enabled
    )
    return created.id


async def marked_doc(conn: AConn, source_id: UUID, marker: str) -> Doc:
    """An asset whose path and title carry ``marker`` (a unique synthetic string)."""
    asset_id = UUID(
        str(
            await scalar(
                conn,
                "INSERT INTO assets (source_id, external_id, path, title) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (source_id, f"x-{uuid4()}", f"docs/{marker}.md", f"Title {marker}"),
            )
        )
    )
    return Doc(asset_id, await new_revision(conn, asset_id))


async def grant(
    conn: AConn,
    asset_id: UUID,
    *principals: str,
    status: str = "known",
    read_at: datetime | None = None,
) -> None:
    """Record permission evidence through the write path (``evidence.record``)."""
    when = read_at or datetime.now(UTC) - timedelta(seconds=1)
    await evidence.record(conn, asset_id, status, list(principals), when)


async def bulk_docs(conn: AConn, source_id: UUID, count_: int, marker: str) -> list[Doc]:
    """``count_`` assets with a current ``fetched`` revision and no permission evidence."""
    cursor = await conn.execute(
        "INSERT INTO assets (source_id, external_id, path, title) "
        "SELECT %s, %s || g, %s || g || '.md', %s || g FROM generate_series(1, %s) g "
        "RETURNING id",
        (source_id, f"bulk-{uuid4()}-", f"docs/{marker}-", f"Title {marker}-", count_),
    )
    ids = [UUID(str(row[0])) for row in await cursor.fetchall()]
    cursor = await conn.execute(
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
        "SELECT id, 'r1', encode(sha256(id::text::bytea), 'hex'), 'fetched' "
        "FROM unnest(%s::uuid[]) AS id RETURNING asset_id, id",
        (ids,),
    )
    revisions = {UUID(str(row[0])): UUID(str(row[1])) for row in await cursor.fetchall()}
    await conn.execute(
        "UPDATE assets a SET current_revision_id = r.id FROM asset_revisions r "
        "WHERE r.asset_id = a.id AND a.id = ANY(%s)",
        (ids,),
    )
    return [Doc(asset_id, revisions[asset_id]) for asset_id in ids]


@dataclass(frozen=True)
class BulkEdge:
    """One relationship written directly (for volume tests) with its evidence revisions."""

    subject: UUID
    key: str
    obj: UUID | None
    evidence: Sequence[Doc]


async def bulk_edges(conn: AConn, edges: Sequence[BulkEdge]) -> None:
    """Write many ``links_to`` relationships with ``link`` evidence in two statements."""
    cursor = await conn.execute(
        "INSERT INTO relationships (subject_asset_id, predicate, object_key, object_asset_id) "
        "SELECT s, 'links_to', k, o FROM unnest(%s::uuid[], %s::text[], %s::uuid[]) AS t(s, k, o) "
        "RETURNING id, subject_asset_id, object_key",
        ([e.subject for e in edges], [e.key for e in edges], [e.obj for e in edges]),
    )
    ids = {(UUID(str(r[1])), str(r[2])): UUID(str(r[0])) for r in await cursor.fetchall()}
    rows = [(ids[(e.subject, e.key)], doc) for e in edges for doc in e.evidence]
    await conn.execute(
        "INSERT INTO relationship_evidence (relationship_id, evidence_asset_id, "
        "evidence_revision_id, anchor, method, review_status) "
        "SELECT r, a, v, %s, 'link', 'explicit' FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[]) "
        "AS t(r, a, v)",
        (
            anchor_text(LineAnchor(1, 1)),
            [r for r, _ in rows],
            [d.asset_id for _, d in rows],
            [d.revision_id for _, d in rows],
        ),
    )
