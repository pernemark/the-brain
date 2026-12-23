"""Code search over the Git mirrors' current files (spec D4, D5; ``docs/work/M08-5.md`` 4, 6, 7).

Zoekt offers, the catalog decides. Zoekt knows no permissions, so it is asked only about files that
were just verified for this caller: the files of the snapshots it serves are read from their
manifests, each names one asset revision, and those that pass ``verify_hits`` are the selection
(``code_selection_calc``). So the text of a file the caller may not see decides nothing, not even
which other files fit in Zoekt's budget of candidates. Zoekt first answers with names only. Its
candidates are mapped by the same manifests and verified again, because a permission may have gone
meanwhile, and only for a file that passes is Zoekt asked for the matching lines. The path, title
and link of a result are the catalog's; only the text of those lines is Zoekt's, and it is that of
the revision named.

Nothing here logs. Errors are ``ValueError`` for a bad limit, the fixed-text errors of
``search_errors``, and what the reads of the catalog raise.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions.hit_verification import MAX_HITS, Hit, Verified, verify_hits
from brain.permissions.index_terms_policy import query_filter
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.search import code_manifest as manifest
from brain.search import zoekt_query_policy as query
from brain.search.code_manifest import SnapshotKey
from brain.search.code_results import CodeHit, CodeLines, CodeResults
from brain.search.code_selection_calc import Repository, select
from brain.search.search_errors import CodeIndexUnavailable
from brain.search.zoekt_answer_calc import FileMatch
from brain.search.zoekt_client import ZoektClient

__all__ = ["CodeHit", "CodeLines", "CodeResults", "search_code"]

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]
Served = Mapping[str, frozenset[str]]

MAX_LIMIT: Final = 50
# How often a search is tried while Zoekt loads other shards.
ATTEMPTS: Final = 2
# Candidates verified at once, at most ``hit_verification.MAX_HITS``.
PIECE: Final = 100
_LIMIT_TEXT: Final = "limit must be an integer from 1 to 50"
_EMPTY: Final = CodeResults((), False, None)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, repr=False)
class _Caller:
    """Who searches, and how their hits are verified."""

    conn: Conn
    subject: Subject
    scope: EffectiveScope
    freshness: Freshness
    clock: Clock

    async def verified[T](self, hits: list[Hit[T]]) -> Verified[T]:
        return await verify_hits(
            self.conn, self.subject, self.scope, hits, freshness=self.freshness, clock=self.clock
        )


def _keys(served: Served, sources: frozenset[str]) -> dict[str, SnapshotKey]:
    """By name, the repositories of ``sources`` that are served at exactly one snapshot."""
    found: dict[str, SnapshotKey] = {}
    for name, versions in served.items():
        named = query.parse_name(name)
        if named is None or str(named[0]) not in sources or len(versions) != 1:
            continue
        (version,) = versions
        if query.is_snapshot(version):
            found[name] = SnapshotKey(*named, version)
    return found


async def _repositories(
    caller: _Caller, served: Served, sources: frozenset[str]
) -> dict[str, Repository]:
    """The served repositories that have a manifest, with each file shown to the caller or not."""
    keys = _keys(served, sources)
    manifests = await manifest.served(caller.conn, list(keys.values()))
    hits = [
        Hit(*ids, (key, path)) for key, held in manifests.items() for path, ids in held.rows.items()
    ]
    shown: dict[SnapshotKey, dict[str, tuple[UUID, UUID]]] = {key: {} for key in manifests}
    for first in range(0, len(hits), MAX_HITS):
        for hit in (await caller.verified(hits[first : first + MAX_HITS])).hits:
            key, path = hit.payload
            shown[key][path] = manifests[key].rows[path]
    found: dict[str, Repository] = {}
    for name, key in keys.items():
        if (held := manifests.get(key)) is not None:
            hidden = [path for path in held.rows if path not in shown[key]]
            complete = len(held.rows) == held.files
            found[name] = Repository(name, key.snapshot, shown[key], hidden, complete)
    return found


async def _candidates(
    caller: _Caller, client: ZoektClient, text: str, sources: frozenset[str]
) -> list[Hit[FileMatch]]:
    """The files that hold ``text`` among those shown to the caller, each asset revision once.

    Zoekt's shards change on their own, and a selection holds for one snapshot only. So what is
    served is compared before and after, and one change starts it all again."""
    for _ in range(ATTEMPTS):
        served = await client.served(sources)
        repositories = await _repositories(caller, served, sources)
        selection = select(repositories.values())
        if not selection.names:
            return []
        found = await client.candidates(text, selection)
        after = await client.served(sources)
        if all(after.get(name) == served[name] for name in selection.names):
            break
    else:
        raise CodeIndexUnavailable
    hits: dict[tuple[UUID, UUID], Hit[FileMatch]] = {}
    for match in found:
        repository = repositories.get(match.repository)
        if match.repository not in selection.names or repository is None:
            continue
        ids = repository.shown.get(match.name)
        if ids is not None and match.version == repository.snapshot:
            hits.setdefault(ids, Hit(*ids, match))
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
    caller = _Caller(conn, subject, scope, freshness, clock)
    candidates = await _candidates(caller, client, text, frozenset(allowed.sources))
    kept: list[CodeHit] = []
    ends: list[datetime] = []
    for first in range(0, len(candidates), PIECE):
        verified = await caller.verified(candidates[first : first + PIECE])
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
