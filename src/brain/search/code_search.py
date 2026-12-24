"""Code search over the Git mirrors' current files (spec D4, D5; ``docs/work/M08-5.md`` 4, 6, 7).

Zoekt offers, the catalog decides. Zoekt knows no permissions, and what it reads decides its time,
its budget of candidates and its errors. So it is asked, for the list of what it serves too, only
about repositories the caller may read in full: every file of a snapshot is looked up in its
manifest, and one that ``whole_sets`` does not find visible keeps the snapshot out. This selection
comes first and from the catalog alone, and its statements are sent also when the sources hold
nothing, so no failure tells of a repository the caller may not read (``docs/work/M08-24.md``). It
only chooses whom Zoekt is asked about.

Zoekt first answers with names only. Its candidates are mapped by the manifest of the same snapshot
and pass ``verify_hits`` at the revision archived, so a file changed since then is never shown, and
only for a file that passes is Zoekt asked for the matching lines. The verified candidates are
ranked by ``code_rank_calc``, never in Zoekt's order, and lines are asked for in that order
(``docs/work/M08-6.md`` 4, 5). The path, title and link of a result are the catalog's; only the text
of those lines is Zoekt's, and it is that of the revision named.

Nothing here logs. Errors are ``ValueError`` for a bad limit, the fixed-text errors of
``search_errors``, and what the reads of the catalog raise.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hit_verification import Hit, Verified, verify_hits
from brain.permissions.index_terms_policy import query_filter
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.permissions.set_visibility import whole_sets
from brain.permissions.views import VisibleAsset
from brain.search import code_manifest as manifest
from brain.search import zoekt_query_policy as query
from brain.search.code_manifest import SnapshotKey
from brain.search.code_rank_calc import rank_key
from brain.search.code_results import CodeHit, CodeLines, CodeResults
from brain.search.zoekt_answer_calc import FileMatch
from brain.search.zoekt_client import ZoektClient

__all__ = [
    "CodeCandidate",
    "CodeCandidates",
    "CodeHit",
    "CodeLines",
    "CodeResults",
    "code_candidates",
    "search_code",
]

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]
Held = Mapping[str, frozenset[str]]

MAX_LIMIT: Final = 50
# Candidates verified at once, at most ``hit_verification.MAX_HITS``.
PIECE: Final = 100
_LIMIT_TEXT: Final = "limit must be an integer from 1 to 50"


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, repr=False)
class CodeCandidate:
    """A verified file that Zoekt offered: the catalog's row, the revision verified, and what to
    ask Zoekt for its lines."""

    asset: VisibleAsset
    revision_id: UUID
    file: FileMatch

    def __repr__(self) -> str:
        return "<CodeCandidate>"


@dataclass(frozen=True, slots=True, repr=False)
class CodeCandidates:
    """The verified candidates, best first, and the earliest end of freshness among them."""

    ranked: tuple[CodeCandidate, ...]
    fresh_until: datetime | None

    def __repr__(self) -> str:
        return "<CodeCandidates>"


_NONE: Final = CodeCandidates((), None)


@dataclass(frozen=True, slots=True, repr=False)
class _Caller:
    """Who searches, and how their hits are verified."""

    conn: Conn
    subject: Subject
    scope: EffectiveScope
    freshness: Freshness
    cache: DecisionCache | None
    clock: Clock

    async def verified[T](self, hits: list[Hit[T]]) -> Verified[T]:
        return await verify_hits(
            self.conn,
            self.subject,
            self.scope,
            hits,
            freshness=self.freshness,
            cache=self.cache,
            clock=self.clock,
        )


async def _readable(caller: _Caller, sources: frozenset[str]) -> list[tuple[str, SnapshotKey]]:
    """The snapshots of the repositories of ``sources`` that the caller may read in full, each with
    its repository's name: none, one or both of the two kept.

    A file is readable when its asset may be seen at its *current* revision, whichever was
    archived: an older revision is visible exactly when its asset is. A manifest that lost a row
    does not name every file of the shard, so nobody may read that shard.

    Both reads are made whatever there is, and a failure of one is raised, never taken as nothing
    readable (M08-24 decision 5)."""
    manifests = await manifest.complete(caller.conn, sources)
    whole = await whole_sets(
        caller.conn,
        caller.subject,
        caller.scope,
        list(manifests.values()),
        freshness=caller.freshness,
        clock=caller.clock,
    )
    return [
        (query.repository_name(key.source_id, key.repo_key), key)
        for index, key in enumerate(manifests)
        if index in whole
    ]


def _served(readable: Iterable[tuple[str, SnapshotKey]], held: Held) -> dict[str, SnapshotKey]:
    """By name, the repositories that Zoekt serves at exactly one snapshot, when that one is
    readable. One entry for each name: of two readable snapshots only the one served."""
    return {name: key for name, key in readable if held.get(name) == frozenset({key.snapshot})}


async def _candidates(
    caller: _Caller,
    client: ZoektClient,
    text: str,
    sources: frozenset[str],
    until: float | None,
) -> list[Hit[FileMatch]]:
    """The files that hold ``text`` in the repositories the caller may read in full, each once, at
    the revision archived. Without such a repository Zoekt cannot fail and no time is over."""
    readable = await _readable(caller, sources)
    if not readable:
        return []
    asked = _served(readable, await client.served({name for name, _ in readable}, until))
    snapshots = {name: key.snapshot for name, key in asked.items()}
    matches = await client.candidates(text, snapshots, until)
    offered = [(asked[match.repository], match) for match in matches]
    rows = await manifest.rows(caller.conn, [(key, match.name) for key, match in offered])
    hits: dict[UUID, Hit[FileMatch]] = {}
    for key, match in offered:
        row = rows.get((key, match.name))
        if row is not None:
            hits.setdefault(row.asset_id, Hit(row.asset_id, row.archived, match))
    return list(hits.values())


async def code_candidates(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    text: str,
    *,
    freshness: Freshness,
    client: ZoektClient,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
    until: float | None = None,
) -> CodeCandidates:
    """Every verified file that holds ``text``, best first (``code_rank_calc``), without its
    lines. A refused text, a pair without a query filter and a service without Zoekt give none,
    before any request. ``until``, in the event loop's clock, ends the requests to Zoekt and not
    the reads of the catalog before them; it only shortens Zoekt's own time."""
    if not client.configured or not query.accepts(text):
        return _NONE
    allowed = query_filter(subject, scope, clock())
    if allowed is None:
        return _NONE
    caller = _Caller(conn, subject, scope, freshness, cache, clock)
    offered = await _candidates(caller, client, text, frozenset(allowed.sources), until)
    kept: list[CodeCandidate] = []
    ends: list[datetime] = []
    for first in range(0, len(offered), PIECE):
        verified = await caller.verified(offered[first : first + PIECE])
        # From here on only verified hits exist: every rank and count is taken from these.
        kept += [
            CodeCandidate(hit.asset, hit.asset.current_revision_id, hit.payload)
            for hit in verified.hits
            if hit.asset.current_revision_id is not None
        ]
        if verified.fresh_until is not None:
            ends.append(verified.fresh_until)
    kept.sort(key=lambda one: rank_key(one.asset.path, one.asset.id, text))
    return CodeCandidates(tuple(kept), min(ends, default=None))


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
    ``subject`` may see within ``scope``, best first, at most ``limit``.

    The limit is checked first (``ValueError``). A refused text, a pair without a query filter and
    a service without Zoekt give the same empty answer as no match, before any request."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(_LIMIT_TEXT)
    found = await code_candidates(
        conn, subject, scope, text, freshness=freshness, client=client, clock=clock
    )
    kept: list[CodeHit] = []
    deadline = client.deadline()
    for one in found.ranked:
        if len(kept) > limit:
            break
        lines = await client.lines(text, one.file, deadline)
        if lines is not None:
            kept.append(CodeHit(one.asset, one.revision_id, lines))
    return CodeResults(tuple(kept[:limit]), len(kept) > limit, found.fresh_until)
