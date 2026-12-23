"""The documents of a source that no ledger entry describes (``docs/work/M12-4.md`` decision 4).

An entry describes the chunks ``0`` to ``chunks - 1`` of its asset. Every other document whose
``perm_source`` is the source is deleted: left by a lost entry, a lost delete or a write that no
ledger followed. Only ``asset_id`` and ``chunk`` are read. The caller holds the index lock shared
and the source's lock, has written what the catalog holds and has refreshed the index, so no live
item is missing meanwhile.
"""

from __future__ import annotations

import json
from typing import Any, Final
from uuid import UUID

from brain.permissions.index_terms_policy import FIELD_SOURCE
from brain.search import index_ledger as ledger
from brain.search.bulk_calc import Action
from brain.search.index_writer import Writer
from brain.search.search_errors import IndexRejected

PAGE: Final = 1_000


def _body(source_id: UUID, after: list[Any] | None) -> bytes:
    query: dict[str, Any] = {
        "size": PAGE,
        "_source": ["asset_id", "chunk"],
        "track_total_hits": False,
        "query": {"bool": {"filter": [{"term": {FIELD_SOURCE: str(source_id)}}]}},
        "sort": [{"asset_id": "asc"}, {"chunk": "asc"}],
    }
    if after is not None:
        query["search_after"] = after
    return json.dumps(query).encode()


def _hits(answer: dict[str, Any]) -> list[tuple[str, UUID | None, object, list[Any]]]:
    """``(id, asset, chunk, sort values)`` of a whole answer; ``IndexRejected`` otherwise."""
    shards, hits = answer.get("_shards"), answer.get("hits")
    if answer.get("timed_out") is not False or not isinstance(shards, dict):
        raise IndexRejected
    if shards.get("failed") != 0 or not isinstance(hits, dict):
        raise IndexRejected
    found: list[tuple[str, UUID | None, object, list[Any]]] = []
    if not isinstance(listed := hits.get("hits"), list):
        raise IndexRejected
    for hit in listed:
        if not isinstance(hit, dict):
            raise IndexRejected
        doc_id, stored, sort = hit.get("_id"), hit.get("_source"), hit.get("sort")
        if not isinstance(doc_id, str) or not isinstance(sort, list):
            raise IndexRejected
        stored = stored if isinstance(stored, dict) else {}
        try:
            asset: UUID | None = UUID(str(stored.get("asset_id")))
        except ValueError:
            asset = None  # no entry describes it
        found.append((doc_id, asset, stored.get("chunk"), sort))
    return found


async def sweep(writer: Writer) -> int:
    """Delete the documents of the writer's source that no entry describes; how many."""
    after: list[Any] | None = None
    deleted = 0
    while True:
        answer = await writer.client.search(writer.index, _body(writer.source_id, after))
        if not (page := _hits(answer)):
            return deleted
        held = await ledger.chunk_counts(
            writer.conn, writer.source_id, [asset for _, asset, _, _ in page if asset]
        )
        actions = [
            Action("delete", doc_id)
            for doc_id, asset, chunk, _ in page
            if asset is None or type(chunk) is not int or not 0 <= chunk < held.get(asset, 0)
        ]
        if actions:
            await writer.client.bulk(writer.index, actions)
            deleted += len(actions)
        after = page[-1][3]
