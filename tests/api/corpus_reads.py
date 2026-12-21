"""``read_in_run`` over the synthetic leak corpus (``tests/permissions/leak/corpus.py``, reused
unchanged): the identities of the corpus subjects and their planned answers. Synthetic data only.

``alice`` and ``bob`` are users mapped to ``readers`` and ``editors``; ``indexer`` is a service
identity holding ``admins`` over the corpus's main source. The app has a pool of one connection
(``read_support.pool_settings``), so every request of a test runs on one backend.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx

from brain.core import service_identities as si
from brain.core.catalog import evidence
from brain.permissions.views import VisibleCounts
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.read_support import ASSET, ASSETS, Reads, pool_settings, reads_app
from tests.permissions.leak.corpus import Corpus
from tests.permissions.leak.harness import AConn

NEVER = UUID("00000000-0000-4000-8000-00000000dead")  # as tests/permissions/leak/harness.py


@dataclass
class CorpusReads:
    reads: Reads
    corpus: Corpus
    service: str

    def token(self, name: str) -> str:
        if name == "indexer":
            return self.reads.token("service", self.service)
        return self.reads.token("user", name)

    async def asset(self, name: str, asset_id: Any, **kwargs: Any) -> httpx.Response:
        return await self.reads.get(ASSET.format(asset_id), self.token(name), **kwargs)

    async def listed(self, name: str, source: Any, **kwargs: Any) -> httpx.Response:
        params = {"source": str(source)}
        return await self.reads.get(ASSETS, self.token(name), params=params, **kwargs)


async def new_service(conn: AConn, corpus: Corpus, sources: list[UUID]) -> str:
    name = f"indexer-{uuid4().hex[:12]}"
    await si.upsert(conn, name)
    await si.set_principals(conn, name, [corpus.rig.principal("admins")])
    await si.set_sources(conn, name, sources)
    return name


@asynccontextmanager
async def corpus_reads(
    url: str, conn: AConn, corpus: Corpus, secrets_dir: Path
) -> AsyncIterator[CorpusReads]:
    """The app over ``corpus``, its pool open for the block."""
    rig = corpus.rig
    mapping = FakeMappingProvider(
        direct={"alice": [rig.principal("readers")], "bob": [rig.principal("editors")]}
    )
    service = await new_service(conn, corpus, [corpus.source])
    reads = reads_app(pool_settings(url, secrets_dir), mapping=mapping)
    async with reads.app.router.lifespan_context(reads.app):
        yield CorpusReads(reads, corpus, service)


async def grant(conn: AConn, corpus: Corpus, asset_id: UUID, *groups: str) -> None:
    """New current ``known`` evidence for ``asset_id``, granting the corpus groups given."""
    principals = [corpus.rig.principal(group) for group in groups]
    await evidence.record(conn, asset_id, "known", principals, datetime.now(UTC))


def counts_json(counts: list[VisibleCounts]) -> list[dict[str, Any]]:
    """``VisibleCounts`` as the test routes render them."""
    return [
        {
            **{key: value for key, value in vars(row).items() if key != "collection_id"},
            "collection_id": None if row.collection_id is None else str(row.collection_id),
        }
        for row in counts
    ]


def paths(response: httpx.Response) -> list[str]:
    return sorted(asset["path"] for asset in response.json()["assets"])


def total(response: httpx.Response) -> int:
    return sum(row["total"] for row in response.json()["counts"])
