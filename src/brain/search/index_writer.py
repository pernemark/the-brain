"""Writes of one source to the index and then to the ledger (``docs/work/M08-3.md`` 6).

Documents are written first, then their entries in one transaction, so a crash between the two
leaves the asset pending. The permission fields are those of ``terms_for_assets``, read right
before the write; an asset it leaves out loses its documents and its entry.

The locks end with the database session, and a bulk call that is under way does not. So each call
that writes or deletes whole documents has a version of its own, taken on the connection that holds
the locks (``index_ledger.next_version``; ``docs/work/M12-75.md`` decisions 1 to 4): the index
refuses it once the next holder has written these documents.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from brain.core.engine_env import Env
from brain.permissions.evaluator import freshness_from_settings
from brain.permissions.index_terms import terms_for_assets
from brain.permissions.index_terms_policy import IndexTerms
from brain.search import index_ledger as ledger
from brain.search.bulk_calc import Action, doc_id
from brain.search.index_content import Content
from brain.search.opensearch_client import OpenSearchClient


def _deletes(asset_id: UUID, first: int, end: int, version: int) -> list[Action]:
    return [
        Action("delete", doc_id(asset_id, chunk), version=version) for chunk in range(first, end)
    ]


@dataclass(frozen=True)
class Writer:
    env: Env
    conn: ledger.Conn
    client: OpenSearchClient
    source_id: UUID
    index: str
    layout: str
    marks_lost: bool = False  # ask for a lost result to be made again; not in a rebuild

    async def terms(self, asset_ids: list[UUID]) -> dict[UUID, IndexTerms]:
        """The index terms of the live assets among ``asset_ids``."""
        async with self.conn.transaction():
            return await terms_for_assets(
                self.conn,
                asset_ids,
                freshness=freshness_from_settings(self.env.settings),
                clock=self.env.clock,
            )

    async def remove(self, assets: list[ledger.Indexed]) -> None:
        """Delete the documents and then the entries of ``assets``."""
        if not assets:
            return
        version = await ledger.next_version(self.conn, [asset.asset_id for asset in assets])
        actions = [
            action
            for asset in assets
            for action in _deletes(asset.asset_id, 0, asset.chunks, version)
        ]
        await self.client.bulk(self.index, actions)
        await ledger.save(self.conn, [], [asset.asset_id for asset in assets])

    async def write(self, group: list[tuple[ledger.Pending, Content]]) -> None:
        """Index the documents of each asset and drop those past their new count."""
        if not group:
            return
        asset_ids = [pending.asset_id for pending, _ in group]
        terms = await self.terms(asset_ids)
        version = await ledger.next_version(self.conn, asset_ids)
        now = self.env.clock()
        actions: list[Action] = []
        upserts: list[tuple[object, ...]] = []
        removed: list[UUID] = []
        for pending, content in group:
            found = terms.get(pending.asset_id)
            if found is None:
                actions += _deletes(pending.asset_id, 0, pending.chunks, version)
                removed.append(pending.asset_id)
                continue
            fields = found.fields()
            count = len(content.documents)
            actions += [
                Action("index", doc_id(pending.asset_id, number), {**document, **fields}, version)
                for number, document in enumerate(content.documents)
            ]
            actions += _deletes(pending.asset_id, count, pending.chunks, version)
            # Without the link the entry stays pending, so the next job looks again.
            lost = content.lost is not None
            upserts.append(
                (
                    pending.asset_id,
                    self.source_id,
                    pending.revision_id,
                    None if lost else pending.link_outcome,
                    None if lost else pending.extraction_id,
                    found.evidence,
                    pending.meta_digest,
                    self.layout,
                    self.index,
                    count,
                    content.reason,
                    now,
                )
            )
        await self.client.bulk(self.index, actions)
        await ledger.save(self.conn, upserts, removed)

    async def refresh(self, group: list[ledger.Pending]) -> list[ledger.Pending]:
        """Update only the permission fields, reading no content. Returns the assets whose
        documents were not all there: their entries are gone, and they are rewritten. The one write
        without a version: a late one can put back older permission fields until the item's next
        evidence, and nothing else (``docs/work/M12-75.md`` decision 3)."""
        if not group:
            return []
        terms = await self.terms([pending.asset_id for pending in group])
        now = self.env.clock()
        actions: list[Action] = []
        left: list[ledger.Indexed] = []
        kept: list[tuple[ledger.Pending, IndexTerms]] = []
        for pending in group:
            found = terms.get(pending.asset_id)
            if found is None:
                left.append(ledger.Indexed(pending.asset_id, pending.chunks))
                continue
            kept.append((pending, found))
            actions += [
                Action("update", doc_id(pending.asset_id, number), found.fields())
                for number in range(pending.chunks)
            ]
        missing = await self.client.bulk(self.index, actions)
        gaps = [
            pending
            for pending, _ in kept
            if any(doc_id(pending.asset_id, n) in missing for n in range(pending.chunks))
        ]
        gone = {pending.asset_id for pending in gaps}
        await ledger.refreshed(
            self.conn,
            [
                (found.evidence, self.layout, now, pending.asset_id)
                for pending, found in kept
                if pending.asset_id not in gone
            ],
        )
        await ledger.save(self.conn, [], list(gone))
        await self.remove(left)
        return gaps
