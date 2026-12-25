"""A world for a lost extraction result (M12-92): the real extract job, index job and object store.

Each test has a bucket of its own, since the bucket check reads all of one. Objects are removed and
damaged behind the adapter's back. Synthetic content only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from brain.config import Settings
from brain.core.catalog import assets
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.content_check import Report, check
from brain.core.content_store import ContentStore, object_key
from brain.core.engine_env import Env
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.testing import services
from tests.core.content_store_support import (
    S3Backdoor,
    new_bucket_name,
    raw_client,
    set_age,
    settings_for,
    write_secrets,
)
from tests.extraction.job_support import Adapter, document, job
from tests.search.support import ALICE, PLAIN, World


class LostWorld(World):
    def __init__(self, database_url: str, secrets_dir: Path) -> None:
        super().__init__(database_url)
        self.database_url = database_url
        self.endpoint = services.require(services.S3_ENDPOINT)
        keys = (services.require(services.S3_ACCESS_KEY), services.require(services.S3_SECRET_KEY))
        self.secrets_dir = write_secrets(secrets_dir, *keys)
        self.client = raw_client(self.endpoint, *keys)
        self.bucket = new_bucket_name()
        self.backdoor = S3Backdoor(self.endpoint, self.bucket)
        self.backdoor.create_bucket()
        self.adapter = Adapter()
        self.blobs: ContentStore = self.store_of(self.bucket)

    def store_settings(self, bucket: str, endpoint: str | None = None) -> Settings:
        return settings_for(self.secrets_dir, endpoint or self.endpoint, bucket)

    def store_of(self, bucket: str, endpoint: str | None = None) -> S3ContentStore:
        return S3ContentStore(self.store_settings(bucket, endpoint), lambda: self.connect())

    @property
    def env(self) -> Env:
        return Env(self.settings, self.connect, self.blobs, lambda: datetime.now(UTC) + self.skew)

    # --- the catalog ---------------------------------------------------------------------------

    async def item(
        self,
        source: UUID,
        external_id: str,
        word: str,
        *,
        extracted: bool = True,
        collection: UUID | None = None,
    ) -> UUID:
        """One fetched item whose text is ``word`` (none if empty), extracted by the real job
        unless not asked."""
        ref = await self.blobs.put(document(word) if word else b"layout lines\n", PLAIN)
        revision = uuid4().hex
        change = Change(
            source,
            external_id,
            "added",
            revision,
            collection_id=collection,
            path=external_id,
            title=f"title of {external_id}",
            revision=RevisionInput(revision, content_hash=ref.content_hash, media_type=PLAIN),
        )
        async with self.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        await self.grant(done.asset_id, (ALICE,))
        if extracted:
            await self.extract(source)
        return done.asset_id

    # --- the jobs ------------------------------------------------------------------------------

    async def extract(self, source: UUID) -> None:
        handler = extract_job.build_handler(self.env, Extractors((self.adapter,)))
        await handler(job(source))

    async def heal(self, source: UUID) -> None:
        """What the next sync or reconcile starts."""
        await self.extract(source)
        await self.run(source)

    async def bucket_check(self) -> Report:
        async with self.connect() as conn:
            await conn.set_autocommit(True)
            return await check(conn, self.blobs)

    # --- the objects ---------------------------------------------------------------------------

    async def result_hash(self, asset: UUID) -> str:
        rows = await self.rows(
            "SELECT e.result_hash FROM revision_extractions l JOIN extractions e "
            "ON e.id = l.extraction_id WHERE l.asset_id = %s",
            asset,
        )
        return str(rows[0][0])

    async def source_hash(self, asset: UUID) -> str:
        rows = await self.rows(
            "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
            "ON r.id = a.current_revision_id WHERE a.id = %s",
            asset,
        )
        return str(rows[0][0])

    def remove(self, content_hash: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=object_key(content_hash))

    def damage(self, content_hash: str) -> None:
        self.backdoor.overwrite(content_hash, b"not what was stored")

    async def age(self, content_hash: str) -> None:
        await set_age(self.database_url, content_hash, timedelta(days=2))

    # --- what can be seen ----------------------------------------------------------------------

    async def found(self, word: str) -> set[str]:
        """The assets that a match of ``word`` in the text finds."""
        await self.refresh()
        query = {"query": {"match": {"body": word}}, "size": 100}
        answer = await self.call("POST", f"/{self.alias}/_search", query)
        assert answer.status_code == 200, answer.text
        return {hit["_source"]["asset_id"] for hit in answer.json()["hits"]["hits"]}

    async def selections(self) -> dict[UUID, str]:
        rows = await self.rows("SELECT asset_id, selection FROM revision_extractions")
        return {row[0]: row[1] for row in rows}

    async def ledger(self) -> set[str]:
        return {row[0] for row in await self.rows("SELECT content_hash FROM content_objects")}

    async def complete(self, asset: UUID) -> bool:
        entry = (await self.entries())[asset]
        return entry["link_outcome"] == "extracted" and entry["extraction_id"] is not None
