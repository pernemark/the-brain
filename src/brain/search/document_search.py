"""Hybrid keyword and vector search of the document index (spec D5, D6; ``docs/work/M08-4.md``).

The index narrows, the catalog decides. Both candidate requests carry the permission filter of the
query, and every candidate then passes ``verify_hits`` before its order, count, title or text is
used: ranks are fused over verified hits only, and the text of a document is asked for only once
its asset, revision and visibility are verified. So a document the caller may not see changes
nothing in the answer, and its text never leaves the index.

Nothing here logs. Errors are ``ValueError`` for a bad limit, the fixed-text errors of
``search_errors``, and what the query of ``verify_hits`` raises. PostgreSQL is read only through
the given connection, inside ``verify_hits``, after the last candidate request has answered.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.embeddings import Embedder, EmbeddingInputError, EmbeddingsFailed, embed
from brain.core.principals import Subject
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hit_verification import Hit, verify_hits
from brain.permissions.index_terms_policy import query_filter
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.permissions.views import VisibleAsset
from brain.search import document_query_policy as policy
from brain.search import place_calc
from brain.search import search_answer_calc as answers
from brain.search.document_results import DocumentHit, DocumentResults, Passage
from brain.search.fusion_calc import (
    Chunk,
    ItemKey,
    fused_assets,
    item_key,
    ordered,
    passage_chunks,
)
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_answer_calc import Candidate

__all__ = ["DocumentHit", "DocumentResults", "Passage", "search_documents"]

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

MAX_LIMIT: Final = 50
MAX_PASSAGES: Final = 3
QUERY_EMBED_TIMEOUT: Final = 10.0
_LIMIT_TEXT: Final = "limit must be an integer from 1 to 50"
_EMPTY: Final = DocumentResults((), False, None)


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def _query_vector(
    embedder: Embedder | None, space_key: str | None, text: str
) -> tuple[float, ...] | None:
    """The vector of ``text`` in the index's own space, or ``None``: the search is then keyword
    only. A vector of one space is never compared with those of another (M08-1)."""
    if embedder is None or space_key is None or embedder.space.key != space_key:
        return None
    if len(text) > embedder.max_text_chars:
        return None
    try:
        batch = await embed(embedder, [text], "query", timeout=QUERY_EMBED_TIMEOUT)
    except (EmbeddingsFailed, EmbeddingInputError):
        return None
    return batch.vectors[0] if batch.space.key == space_key else None


async def _passages(
    client: OpenSearchClient,
    index: str,
    text: str,
    kept: list[tuple[VisibleAsset, list[int]]],
) -> tuple[DocumentHit, ...]:
    """The hits of the verified ``kept`` assets; one whose text is gone from the index, or is
    stored malformed, is left out."""
    wanted = [
        Candidate(asset.id, asset.current_revision_id, chunk)
        for asset, chunks in kept
        if asset.current_revision_id is not None
        for chunk in chunks
    ]
    body = policy.mget_body((want.asset_id, want.chunk) for want in wanted)
    found = answers.stored(await client.mget(index, body), wanted)
    hits: list[DocumentHit] = []
    for asset, _ in kept:
        passages = tuple(
            Passage(want.chunk, *shown)
            for want, stored in zip(wanted, found, strict=True)
            if want.asset_id == asset.id
            and stored is not None
            and (shown := place_calc.shown(stored.anchors, stored.body, stored.starts, text))
        )
        if passages and asset.current_revision_id is not None:
            hits.append(DocumentHit(asset, asset.current_revision_id, passages))
    return tuple(hits)


async def search_documents(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    text: str,
    *,
    limit: int,
    freshness: Freshness,
    client: OpenSearchClient,
    alias: str,
    embedder: Embedder | None,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
) -> DocumentResults:
    """The documents of ``alias`` that match ``text`` and that ``subject`` may see within
    ``scope``, best first, at most ``limit``.

    The limit is checked first (``ValueError``). A refused text, a pair without a query filter and
    an alias that does not exist give the same empty answer as no match, before any search."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(_LIMIT_TEXT)
    if not policy.accepts(text) or (allowed := query_filter(subject, scope, clock())) is None:
        return _EMPTY
    found = await client.index_mapping(alias)
    if found is None:
        return _EMPTY
    index, space_key = answers.current_index(alias, found)
    vector = await _query_vector(embedder, space_key, text)
    bodies = [policy.keyword_body(allowed, text)]
    if vector is not None:
        bodies.append(policy.vector_body(allowed, vector))
    ranked = [
        answers.candidates(await client.search(index, body), policy.CANDIDATE_BUDGET)
        for body in bodies
    ]
    verified = await verify_hits(
        conn,
        subject,
        scope,
        [
            Hit(
                candidate.asset_id,
                candidate.revision_id,
                (number, candidate.score, candidate.chunk),
            )
            for number, candidates in enumerate(ranked)
            for candidate in candidates
        ],
        freshness=freshness,
        cache=cache,
        clock=clock,
    )
    # From here on only verified hits exist: every rank, position and count is taken from these.
    scored: list[list[tuple[float, Chunk]]] = [[] for _ in ranked]
    assets: dict[UUID, VisibleAsset] = {}
    for hit in verified.hits:
        number, score, chunk = hit.payload
        scored[number].append((score, (hit.asset.id, chunk)))
        assets[hit.asset.id] = hit.asset

    def key(asset: UUID) -> ItemKey:
        return item_key(assets[asset].path, assets[asset].title, asset)

    lists = [ordered(found, key) for found in scored]
    order = fused_assets(lists, key)
    if not order:
        return DocumentResults((), False, verified.fresh_until)
    chunks = passage_chunks(lists, MAX_PASSAGES)
    kept = [(assets[asset], chunks[asset]) for asset in order[:limit]]
    hits = await _passages(client, index, text, kept)
    return DocumentResults(hits, len(order) > limit, verified.fresh_until)
