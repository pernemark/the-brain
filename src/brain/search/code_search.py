"""Code search over the Git mirrors' current files (spec D4, D5; ``docs/work/M08-5.md`` 4, 6, 7).

Zoekt offers, the catalog decides. A query is narrowed to the caller's sources, but Zoekt knows no
permissions. It is first asked only which files match, so that nothing of its answer, not even its
size, depends on content nobody has verified. Every file is then mapped, through the manifest of
the exact snapshot it came from, to one asset revision, and passes ``verify_hits``. A file that
cannot be mapped, is not current or may not be seen is dropped, and nothing of it, not even that it
was there, is in the answer. Only for a verified file is Zoekt asked for the matching lines. The
path, title and link of a result are the catalog's; only the text of those lines is Zoekt's, and it
is that of the revision named.

Nothing here logs. Errors are ``ValueError`` for a bad limit, the fixed-text errors of
``search_errors``, and what the reads of the catalog raise.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions.hit_verification import Hit, verify_hits
from brain.permissions.index_terms_policy import query_filter
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.search import code_items_policy as items
from brain.search import code_manifest as manifest
from brain.search import zoekt_query_policy as query
from brain.search.code_manifest import FileKey
from brain.search.code_results import CodeHit, CodeLines, CodeResults
from brain.search.zoekt_answer_calc import FileMatch
from brain.search.zoekt_client import ZoektClient

__all__ = ["CodeHit", "CodeLines", "CodeResults", "search_code"]

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

MAX_LIMIT: Final = 50
# Candidates verified at once, at most ``hit_verification.MAX_HITS``.
PIECE: Final = 100
_LIMIT_TEXT: Final = "limit must be an integer from 1 to 50"
_EMPTY: Final = CodeResults((), False, None)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _key(match: FileMatch, sources: frozenset[str]) -> FileKey | None:
    """The manifest key ``match`` names, or ``None`` when it is not of a source in ``sources``."""
    named = query.parse_name(match.repository)
    if named is None or str(named[0]) not in sources or not query.is_snapshot(match.version):
        return None
    try:
        path = match.name.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return FileKey(*named, match.version, items.escape(path))


async def _mapped(
    conn: Conn, found: Sequence[FileMatch], sources: frozenset[str]
) -> list[Hit[FileMatch]]:
    """The asset revision of each file of ``found`` that has one, each revision once."""
    keyed = [(key, match) for match in found if (key := _key(match, sources)) is not None]
    ids = await manifest.mapped(conn, [key for key, _ in keyed])
    hits: dict[tuple[UUID, UUID], Hit[FileMatch]] = {}
    for (_, match), mapped in zip(keyed, ids, strict=True):
        if mapped is not None:
            hits.setdefault(mapped, Hit(*mapped, match))
    return list(hits.values())


async def search_code(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    text: str,
    *,
    limit: int,
    freshness: Freshness,
    client: ZoektClient,
    clock: Clock = _utc_now,
) -> CodeResults:
    """The current files that hold ``text`` literally, in their content or path, and that
    ``subject`` may see within ``scope``, at most ``limit``.

    The limit is checked first (``ValueError``). A refused text, a pair without a query filter and
    a service without Zoekt give the same empty answer as no match, before any request."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(_LIMIT_TEXT)
    if not client.configured or not query.accepts(text):
        return _EMPTY
    allowed = query_filter(subject, scope, clock())
    if allowed is None:
        return _EMPTY
    found = await client.candidates(text, allowed.sources)
    candidates = await _mapped(conn, found, frozenset(allowed.sources))
    kept: list[CodeHit] = []
    ends: list[datetime] = []
    for first in range(0, len(candidates), PIECE):
        piece = candidates[first : first + PIECE]
        verified = await verify_hits(conn, subject, scope, piece, freshness=freshness, clock=clock)
        deadline = client.deadline()
        # From here on only verified hits exist: every count is taken from these.
        for hit in verified.hits:
            if hit.asset.current_revision_id is None or len(kept) > limit:
                continue
            lines = await client.lines(text, hit.payload, deadline)
            if lines is not None:
                kept.append(CodeHit(hit.asset, hit.asset.current_revision_id, lines))
        if verified.fresh_until is not None:
            ends.append(verified.fresh_until)
        if len(kept) > limit:
            break
    return CodeResults(tuple(kept[:limit]), len(kept) > limit, min(ends, default=None))
