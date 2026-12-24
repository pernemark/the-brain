"""The documents of a source that no ledger entry describes (``docs/work/M12-4.md`` decision 4).

An entry describes the chunks ``0`` to ``chunks - 1`` of its asset. Every other document whose
``perm_source`` is the source is deleted: left by a lost entry, a lost delete or a write that no
ledger followed. Only ``asset_id`` and ``chunk`` are read. The caller holds the index lock shared
and the source's lock, has written what the catalog holds and has refreshed the index, so no live
item is missing meanwhile.

:func:`settle` ends every index job: it takes what a late call left where no version stood that
could refuse it (``docs/work/M12-75.md`` decision 5).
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
Found = tuple[str, dict[str, Any], list[Any]]


def _of_source(source_id: UUID) -> dict[str, Any]:
    return {"bool": {"filter": [{"term": {FIELD_SOURCE: str(source_id)}}]}}


def _hits(answer: dict[str, Any]) -> list[Found]:
    """``(id, fields, sort values)`` of a whole answer; ``IndexRejected`` otherwise."""
    shards, hits = answer.get("_shards"), answer.get("hits")
    if answer.get("timed_out") is not False or not isinstance(shards, dict):
        raise IndexRejected
    if shards.get("failed") != 0 or not isinstance(hits, dict):
        raise IndexRejected
    found: list[Found] = []
    if not isinstance(listed := hits.get("hits"), list):
        raise IndexRejected
    for hit in listed:
        if not isinstance(hit, dict):
            raise IndexRejected
        doc_id, stored, sort = hit.get("_id"), hit.get("_source"), hit.get("sort")
        if not isinstance(doc_id, str) or not isinstance(sort, list):
            raise IndexRejected
        found.append((doc_id, stored if isinstance(stored, dict) else {}, sort))
    return found


async def documents_page(
    writer: Writer,
    query: dict[str, Any],
    fields: list[str],
    after: list[Any] | None,
    size: int,
) -> list[Found]:
    """``(id, fields, sort values)`` of the next documents that ``query`` matches, by asset and
    chunk; ``after`` is the sort values of the last one before them."""
    body: dict[str, Any] = {
        "size": size,
        "_source": fields,
        "track_total_hits": False,
        "query": query,
        "sort": [{"asset_id": "asc"}, {"chunk": "asc"}],
    }
    if after is not None:
        body["search_after"] = after
    return _hits(await writer.client.search(writer.index, json.dumps(body).encode()))


def _asset(stored: dict[str, Any]) -> UUID | None:
    try:
        return UUID(str(stored.get("asset_id")))
    except ValueError:
        return None  # no entry describes it


async def sweep(writer: Writer) -> int:
    """Delete the documents of the writer's source that no entry describes; how many."""
    query = _of_source(writer.source_id)
    after: list[Any] | None = None
    deleted = 0
    while page := await documents_page(writer, query, ["asset_id", "chunk"], after, PAGE):
        read = [(doc_id, _asset(stored), stored.get("chunk")) for doc_id, stored, _ in page]
        held = await ledger.chunk_counts(
            writer.conn, writer.source_id, [asset for _, asset, _ in read if asset]
        )
        surplus = [
            doc_id
            for doc_id, asset, chunk in read
            if asset is None or type(chunk) is not int or not 0 <= chunk < held.get(asset, 0)
        ]
        if surplus:
            # No entry to mark: the next holder writes an item that is back because it has none.
            version = await ledger.next_version(writer.conn, [])
            actions = [Action("delete", doc_id, version=version) for doc_id in surplus]
            await writer.client.bulk(writer.index, actions)
            deleted += len(actions)
        after = page[-1][2]
    return deleted


async def settle(writer: Writer) -> None:
    """Sweep the source when it has another number of documents than its entries describe. The last
    step of an index job, under its locks and after its last write."""
    await writer.client.refresh(writer.index)
    query = json.dumps({"query": _of_source(writer.source_id)}).encode()
    documents = await writer.client.count(writer.index, query)
    if documents != await ledger.source_documents(writer.conn, writer.source_id):
        await sweep(writer)
