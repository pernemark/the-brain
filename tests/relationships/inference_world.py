"""A world for the infer job: its own database, the extract job's records and the fake embedder.

Synthetic data only. Documents are the fake extractor's format; explicit claims are written with
``store.record``, and the link job's records directly (:meth:`InferWorld.link_records`).
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import struct
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core.catalog import assets
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.embeddings import Embedder
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import LineAnchor
from brain.relationships import infer_job, store
from brain.relationships.claims import Claim, RevisionRef
from brain.testing.fake_embedder import FakeEmbedder, lexical_vector
from tests.extraction.job_support import (
    PLAIN,
    Adapter,
    Connections,
    CountingStore,
    World,
    job,
)
from tests.relationships.support import claim

# Two documents on one topic (seven of eight words shared) and one unrelated.
TOPIC = "alpha beta gamma delta epsilon zeta eta theta"
TOPIC_TOO = "alpha beta gamma delta epsilon zeta eta iota"
OTHER_TOPIC = "kappa lambda mu nu xi omicron pi rho"
DIMENSION = 256
STATEMENT_T_OF_A = "array_agg(DISTINCT t ORDER BY t)"
Hook = Callable[[], Coroutine[Any, Any, None]]


def embedder(version: str = "1") -> FakeEmbedder:
    fake = FakeEmbedder(DIMENSION)
    if version != "1":
        fake.space = type(fake.space)("fake-hash", version, DIMENSION, "", "")
    return fake


def text_blocks(*texts: str) -> bytes:
    lines = ["layout lines"]
    for number, text in enumerate(texts, 1):
        lines += [f"at lines={number}", f"text {text}"]
    return ("\n".join(lines) + "\n").encode()


def line(number: int) -> str:
    return anchor_text(LineAnchor(number, number))


def stored_cosine(left: str, right: str) -> float:
    """The score two texts should get, computed here: unit vectors kept as float32."""

    def unit(text: str) -> tuple[float, ...]:
        vector = lexical_vector(text, DIMENSION)
        norm = math.sqrt(sum(v * v for v in vector))
        packed = struct.pack(f"<{DIMENSION}f", *(v / norm for v in vector))
        return struct.unpack(f"<{DIMENSION}f", packed)

    return min(1.0, max(0.0, sum(a * b for a, b in zip(unit(left), unit(right), strict=True))))


def digest_of(targets: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(sorted(set(targets))).encode()).hexdigest()


class HookedConnections(Connections):
    """Runs ``after`` once, right after the first statement that holds ``marker`` returned."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.marker = STATEMENT_T_OF_A
        self.after: Hook | None = None

    @contextlib.asynccontextmanager
    async def __call__(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with super().__call__() as conn:
            original = conn.execute

            async def execute(query: Any, params: Any = None, **kwargs: Any) -> Any:
                cursor = await original(query, params, **kwargs)
                text = query.decode() if isinstance(query, bytes) else str(query)
                if self.after is not None and self.marker in text:
                    hook, self.after = self.after, None
                    await hook()
                return cursor

            conn.execute = execute  # type: ignore[method-assign]
            yield conn


class InferWorld(World):
    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.url = url
        hooked = HookedConnections(url)
        self.connect = hooked
        self.store = CountingStore(hooked)
        self.hooked = hooked

    async def doc(
        self, source: UUID, name: str, *texts: str, media_type: str = PLAIN
    ) -> tuple[UUID, UUID]:
        """A new or changed item whose document holds ``texts`` as text blocks."""
        content = text_blocks(*texts) if texts else text_blocks(name)
        return await self.add(source, name, content, media_type=media_type)

    async def extract(self, source: UUID, *adapters: Adapter) -> None:
        await self.run(source, *(adapters or (Adapter(),)))

    async def revision(
        self, source: UUID, name: str, source_revision: str, text: str
    ) -> tuple[UUID, UUID]:
        """Make the named source revision current; the same one again reuses its row."""
        ref = await self.store.put(text_blocks(text), PLAIN)
        observed = RevisionInput(source_revision, content_hash=ref.content_hash, media_type=PLAIN)
        change = Change(source, name, "changed", uuid4().hex, path=name, revision=observed)
        async with self.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        assert done.revision_id is not None
        return done.asset_id, done.revision_id

    async def link_records(self, source: UUID) -> None:
        """What the link job leaves (M09-8): one record per asset, of its current revision."""
        current = (
            "SELECT a.current_revision_id, a.id FROM assets a JOIN asset_revisions r "
            "ON r.id = a.current_revision_id AND r.crawl_status = 'fetched' "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL"
        )
        for revision_id, asset_id in await self.rows(current, source):
            await self.execute(
                "DELETE FROM relationship_links WHERE asset_id = %s AND revision_id <> %s",
                asset_id,
                revision_id,
            )
            await self.execute(
                "INSERT INTO relationship_links (revision_id, asset_id, location_digest, "
                "keys_digest, method_version, truncated) VALUES (%s, %s, %s, %s, 1, false) "
                "ON CONFLICT (revision_id) DO NOTHING",
                revision_id,
                asset_id,
                "0" * 64,
                "0" * 64,
            )

    async def infer(self, source: UUID, model: Embedder | None, *, linked: bool = True) -> None:
        """One inference run, by default after the link job's records."""
        if linked:
            await self.link_records(source)
        handler = infer_job.build_handler(self.env, model)
        await handler(job(source))

    async def say(
        self,
        asset: UUID,
        revision: UUID,
        *claims: Claim,
        method: str = "link",
    ) -> None:
        """Make ``claims`` the asset's evidence of ``method`` (on an autocommit connection)."""
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            done = await store.record(
                conn, RevisionRef(asset, revision), frozenset({method}), list(claims)
            )
        assert done.status == "written"

    async def names(self, asset: UUID, revision: UUID, *keys: str, obj: UUID | None = None) -> None:
        """Explicit ``link`` evidence of ``asset`` for each key, at lines 1, 2, ..."""
        await self.say(
            asset,
            revision,
            *(claim(asset, key, line=n, obj=obj) for n, key in enumerate(keys, 1)),
        )

    async def candidates(
        self, subject: UUID, method: str | None = None
    ) -> list[tuple[str, str, float, str, str | None, str]]:
        """(key, method, score, status, qualifier, anchor) of the subject's inferred evidence."""
        found = await self.rows(
            "SELECT r.object_key, e.method, e.score, e.review_status, e.qualifier, e.anchor "
            "FROM relationships r JOIN relationship_evidence e ON e.relationship_id = r.id "
            "WHERE r.subject_asset_id = %s AND r.predicate = 'related_to' "
            "AND e.method IN ('co_reference', 'embedding') ORDER BY 2, 3 DESC, 1",
            subject,
        )
        return [row for row in found if method is None or row[1] == method]

    async def keys(self, subject: UUID, method: str) -> set[str]:
        return {row[0] for row in await self.candidates(subject, method)}

    async def inference(self, revision: UUID) -> tuple[Any, ...] | None:
        """(space key, extraction id, digest, method version, inferred_at)."""
        found = await self.rows(
            "SELECT space_key, extraction_id, targets_digest, method_version, inferred_at "
            "FROM relationship_inferences WHERE revision_id = %s",
            revision,
        )
        return found[0] if found else None

    async def inferred(self) -> set[UUID]:
        return {r[0] for r in await self.rows("SELECT revision_id FROM relationship_inferences")}

    async def vectors(self) -> list[tuple[Any, ...]]:
        """(revision id, space key, extraction id, vector), ordered."""
        return await self.rows(
            "SELECT revision_id, space_key, extraction_id, vector FROM relationship_vectors "
            "ORDER BY 1, 2"
        )

    async def snapshot(self) -> list[list[tuple[Any, ...]]]:
        """Every row the job writes, with its write times."""
        return [
            await self.rows(f"SELECT * FROM {table} ORDER BY 1, 2")
            for table in (
                "relationships",
                "relationship_evidence",
                "relationship_vectors",
                "relationship_inferences",
            )
        ]
