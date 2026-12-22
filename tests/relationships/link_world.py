"""A world for the link job: its own database, the real extract job and adapters, and assets made
with ``brain.core.catalog``. Synthetic content only (hosts under ``example.org``)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from brain.core.catalog import assets, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.extraction import adapters, extract_job
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import LineAnchor
from brain.relationships import link_job
from tests.extraction.job_support import World, job

PLAIN = "text/plain"
MARKDOWN = "text/markdown"
HTML = "text/html"
XML = "application/xml"
YAML = "application/yaml"
SQL = "application/sql"


def line(first: int, last: int | None = None) -> str:
    return anchor_text(LineAnchor(first, first if last is None else last))


class LinkWorld(World):
    async def connector(self, connector_type: str = "github", *, enabled: bool = True) -> UUID:
        async with self.connect() as conn:
            made = await sources.upsert(
                conn, name=f"s-{uuid4().hex}", connector_type=connector_type, enabled=enabled
            )
        return made.id

    async def collection(self, source: UUID, external_id: str) -> UUID:
        async with self.connect() as conn:
            made = await sources.upsert_collection(conn, source, external_id)
        return made.id

    async def page(
        self,
        source: UUID,
        location: str,
        content: str = "nothing here\n",
        *,
        media_type: str | None = PLAIN,
        external_id: str | None = None,
        title: str | None = None,
        url: str | None = None,
        collection: UUID | None = None,
        status: str = "fetched",
        source_revision: str | None = None,
    ) -> tuple[UUID, UUID]:
        """Add or change one item; ``external_id`` defaults to ``location``. The same
        ``source_revision`` again makes that revision current again."""
        revision = source_revision or uuid4().hex
        event = uuid4().hex
        if status == "fetched":
            ref = await self.store.put(content.encode(), PLAIN)
            observed = RevisionInput(revision, content_hash=ref.content_hash, media_type=media_type)
        else:
            observed = RevisionInput(
                revision, crawl_status=status, media_type=media_type, reason="denied"
            )
        change = Change(
            source,
            external_id or location,
            "changed",
            event,
            path=location,
            title=title,
            canonical_url=url,
            collection_id=collection,
            revision=observed,
        )
        async with self.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        assert done.revision_id is not None
        return done.asset_id, done.revision_id

    async def extract(self, source: UUID) -> None:
        handler = extract_job.build_handler(self.env, adapters.production_extractors(self.settings))
        await handler(job(source))

    async def link(self, source: UUID) -> None:
        await link_job.build_handler(self.env)(job(source))

    async def sync(self, *found: UUID) -> None:
        """What the pipeline does for each source: extract, then link."""
        for source in found:
            await self.extract(source)
            await self.link(source)

    async def edges(self, subject: UUID) -> set[tuple[Any, ...]]:
        """(predicate, key, qualifier, anchor, method, status) of the subject's evidence."""
        found = await self.rows(
            "SELECT r.predicate, r.object_key, e.qualifier, e.anchor, e.method, e.review_status "
            "FROM relationships r JOIN relationship_evidence e ON e.relationship_id = r.id "
            "WHERE r.subject_asset_id = %s",
            subject,
        )
        return set(found)

    async def keys(self, subject: UUID) -> set[str]:
        return {row[1] for row in await self.edges(subject)}

    async def target(self, subject: UUID, key: str) -> UUID | None:
        rows = await self.rows(
            "SELECT object_asset_id FROM relationships "
            "WHERE subject_asset_id = %s AND object_key = %s",
            subject,
            key,
        )
        ((found,),) = rows
        return None if found is None else UUID(str(found))

    async def parses(self, revision: UUID) -> tuple[Any, ...] | None:
        """(file parser, refused, truncated, extraction id) of the revision's parse record."""
        found = await self.rows(
            "SELECT file_parser, refused, truncated, extraction_id FROM relationship_links "
            "WHERE revision_id = %s",
            revision,
        )
        return found[0] if found else None

    async def snapshot(self) -> list[list[tuple[Any, ...]]]:
        return [
            await self.rows(f"SELECT * FROM {table} ORDER BY 1, 2")
            for table in ("relationships", "relationship_evidence", "relationship_links")
        ]
