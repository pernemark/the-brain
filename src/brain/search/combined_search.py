"""One ranked search over documents and code (spec D4, D5; ``docs/work/M08-6.md``).

Nothing here decides who may see content. Both searches give verified hits only, so every rank,
position and count here is taken from what the caller may see. The facts a citation needs are read
again for all of them, and a hit is kept only when every revision it was verified at is still the
asset's current one: where the two searches verified different revisions, neither is used. Lines
are asked of Zoekt last, only while results are wanted.

A caller that can show only some hits says which with ``usable``, so that ``limit`` is not used up
by hits it would drop. It sees only facts the subject may see and can only remove. **Limit:** the
document search has taken its first :data:`MAX_LIMIT` documents before ``usable`` runs. With more
matching documents than that, ``more`` can be true although no further usable hit exists, and a
usable document after them is not found. All of them are the subject's to see.

**Without the code index** (``docs/work/M08-23.md``). ``CodeIndexUnavailable`` ends the code part
and not the search: the documents come, checked, ordered and limited as always, with ``partial``
true and one line in the log. Files that have their lines already keep them, and no more are asked
for. Without a result it stays the error, so that a failure never looks like "nothing found". This
tells nothing of hidden content: Zoekt is asked only about repositories the caller may read in full,
so without one nothing fails and no time runs out (``code_search``). **Limit:** choosing them takes
from the caller's time and can use it up, which a caller with a readable repository can see. That
time depends on the number of repositories, on the files of small ones, on whether the first file by
path of one is hidden, and on his own files (``docs/work/M08-7.md`` criterion 11, amended).

Every other failure fails the whole search. Errors are ``ValueError`` for a bad limit, the
fixed-text errors of ``search_errors``, and what the reads of the catalog raise. The one log line
has fixed text and a class name.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.embeddings import Embedder
from brain.core.principals import Subject
from brain.extraction.anchors import Anchor, LineAnchor, PageAnchor
from brain.permissions import revision_facts, source_notes
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.search import document_query_policy as policy
from brain.search.code_results import CodeLines
from brain.search.code_search import CodeCandidate, CodeCandidates, code_candidates
from brain.search.combined_results import Piece, SearchHit, SearchResults
from brain.search.document_results import DocumentHit
from brain.search.document_search import search_documents
from brain.search.fusion_calc import ItemKey, fused_assets, item_key
from brain.search.opensearch_client import OpenSearchClient
from brain.search.place_calc import parsed_anchors
from brain.search.search_errors import CodeIndexUnavailable, IndexRejected
from brain.search.zoekt_client import ZoektClient

__all__ = ["Piece", "SearchHit", "SearchResults", "search"]

_log = logging.getLogger("brain.search.combined_search")

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

MAX_LIMIT: Final = 50
_LIMIT_TEXT: Final = "limit must be an integer from 1 to 50"
_EMPTY: Final = SearchResults((), False, False, None)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _anchor(texts: Sequence[str]) -> Anchor | None:
    """The anchor that cites a passage: the whole range when all are pages or all are lines,
    otherwise the one anchor they all are. A passage of anything else is ``IndexRejected``."""
    found = parsed_anchors(texts)
    if not found:
        return None
    for kind in (PageAnchor, LineAnchor):
        ranges = [anchor for anchor in found if type(anchor) is kind]
        if len(ranges) == len(found):
            return kind(min(one.first for one in ranges), max(one.last for one in ranges))
    if any(one != found[0] for one in found):
        raise IndexRejected
    return found[0]


def _pieces(lines: tuple[CodeLines, ...], document: DocumentHit | None) -> tuple[Piece, ...]:
    """The code lines, then the passages; one empty piece when only the path matched."""
    pieces = [Piece(found.anchor, found.text) for found in lines]
    if document is not None:
        pieces += [Piece(_anchor(one.anchors), one.snippet) for one in document.passages]
    return tuple(pieces) or (Piece(None, ""),)


async def search(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    text: str,
    *,
    limit: int,
    freshness: Freshness,
    documents: OpenSearchClient,
    alias: str,
    embedder: Embedder | None,
    code: ZoektClient,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
    usable: Callable[[revision_facts.RevisionFacts], bool] | None = None,
    code_until: float | None = None,
) -> SearchResults:
    """The documents and code files that match ``text`` and that ``subject`` may see within
    ``scope``, one result per asset, best first, at most ``limit``. With ``usable``, only hits
    whose facts it accepts are results and counted. ``code_until``, in the event loop's clock, is
    when the requests to Zoekt must be over; without it they have Zoekt's own time.

    The limit is checked first (``ValueError``). A refused text gives the empty answer before any
    request."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(_LIMIT_TEXT)
    if not policy.accepts(text):
        return _EMPTY
    # Always asked for the most, so that ``limit`` never changes the order.
    found = await search_documents(
        conn,
        subject,
        scope,
        text,
        limit=MAX_LIMIT,
        freshness=freshness,
        client=documents,
        alias=alias,
        embedder=embedder,
        cache=cache,
        clock=clock,
    )
    unavailable = False
    files = CodeCandidates((), None)
    try:
        files = await code_candidates(
            conn,
            subject,
            scope,
            text,
            freshness=freshness,
            client=code,
            cache=cache,
            clock=clock,
            until=code_until,
        )
    except CodeIndexUnavailable:
        unavailable = True
    passages: dict[UUID, DocumentHit] = {hit.asset.id: hit for hit in found.hits}
    matches: dict[UUID, CodeCandidate] = {one.asset.id: one for one in files.ranked}
    both = {hit.asset.id: hit.asset for hit in found.hits}
    both |= {one.asset.id: one.asset for one in files.ranked}

    def key(asset: UUID) -> ItemKey:
        return item_key(both[asset].path, both[asset].title, asset)

    order = fused_assets([[(asset, 0) for asset in ranked] for ranked in (passages, matches)], key)
    # Code search gives more candidates the more repositories there are: read in pieces (M08-14).
    facts: dict[UUID, revision_facts.RevisionFacts] = {}
    for first in range(0, len(order), revision_facts.MAX_ASSETS):
        piece = order[first : first + revision_facts.MAX_ASSETS]
        facts |= await revision_facts.current(
            conn, subject, scope, piece, freshness=freshness, cache=cache
        )
    if usable is not None:
        facts = {asset: known for asset, known in facts.items() if usable(known)}
    partial = bool(await source_notes.partial_sources(conn, subject, scope, scope.sources))
    kept: list[SearchHit] = []
    deadline = code.deadline(code_until)
    for asset in order:
        if len(kept) > limit:
            break
        current, document, match = facts.get(asset), passages.get(asset), matches.get(asset)
        verified = {one.revision_id for one in (document, match) if one is not None}
        if current is None or verified != {current.revision_id}:
            continue
        lines: tuple[CodeLines, ...] | None = ()
        if match is not None:
            lines = None
            if not unavailable:
                try:
                    lines = await code.lines(text, match.file, deadline)
                except CodeIndexUnavailable:
                    unavailable = True
            if lines is None and document is None:
                continue
        kept.append(SearchHit(current, _pieces(lines or (), document)))
    if unavailable:
        if not kept:
            raise CodeIndexUnavailable  # outside the handler, and logged by who asked
        error = CodeIndexUnavailable.__name__
        _log.warning("search without the code index", extra={"fields": {"error": error}})
    more = len(kept) > limit or found.more
    ends = [end for end in (found.fresh_until, files.fresh_until) if end is not None]
    return SearchResults(tuple(kept[:limit]), more, partial or unavailable, min(ends, default=None))
