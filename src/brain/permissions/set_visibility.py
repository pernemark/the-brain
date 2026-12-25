"""Which whole sets of assets a subject may see (spec D5; ``docs/work/M08-16.md`` decisions 1 to 5).

**The answer is not a verification.** It only chooses which repositories Zoekt is asked about. Every
candidate Zoekt gives passes ``brain.permissions.hit_verification.verify_hits`` before anything of
it is used. ``brain.search.code_search`` is the only module that may import this one
(``tests/permissions/test_set_visibility_callers.py``).

The rule stays ``permission_policy.decide``, alone. PostgreSQL only groups the assets of a set by
every fact of the rule except the asset, its evidence id and ``read_at``, and gives the earliest and
the latest ``read_at`` of a group; it compares no principal, window or time. With all other facts
equal, an asset is visible exactly when ``now - window < read_at <= now``, which is one interval. So
when the rule finds a group visible at both ends, every asset of it is visible.

Nothing says which asset kept a set out, or why, and nothing is logged. A failure of the query is
raised. A failure while a group is decided, also a ``read_at`` that no ``datetime`` holds
(``infinity``), makes the set of that group not whole and no other.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, NamedTuple
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions import permission_policy
from brain.permissions.evaluator import FACTS_FROM
from brain.permissions.permission_policy import AssetFacts, Freshness
from brain.permissions.scope_policy import EffectiveScope, answers_for

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

# The times are seconds since 1970: a ``timestamptz`` outside the range of ``datetime`` would fail
# the read of every group, and here only the group that holds it. ``%b``: psycopg writes a list of
# ids as text otherwise, and a search asks about every file the subject may read (M08-28).
_GROUPS = (
    "SELECT k.position, a.source_id, s.connector_type, s.enabled, gone.deleted, "
    "a.current_evidence_id IS NOT NULL, e.status, e.principals, r.id IS NOT NULL, "
    "count(*), extract(epoch FROM min(e.read_at)), extract(epoch FROM max(e.read_at)) "
    f"{FACTS_FROM}"
    "JOIN unnest(%b::int[], %b::uuid[]) AS k (position, id) ON k.id = a.id "
    "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9"
)
# Ids of one statement. A set may span two: its groups are decided apart, and the sizes add up. With
# 500,000 ids PostgreSQL's parallel plan needed more shared memory than a container has by default
# (64 MiB), and the statement failed.
MAX_IDS: Final = 50_000
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
# In place of the ids of a group's assets and evidence. The rule reads whether there is evidence,
# not which.
_SOME: Final = UUID(int=0)


class _Group(NamedTuple):
    """One row of the query: assets of one set that differ in id, evidence id and ``read_at``
    only. The times are decimals, ``None`` without evidence."""

    position: int
    source_id: UUID
    connector_type: str
    enabled: bool
    deleted: bool
    has_evidence: bool
    status: str | None
    principals: list[str] | None
    fetched: bool
    size: int
    earliest: Decimal | None
    latest: Decimal | None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _time(seconds: Decimal | None) -> datetime | None:
    """Exact: PostgreSQL gives a decimal of whole microseconds. ``OverflowError`` when no
    ``datetime`` holds it."""
    if seconds is None:
        return None
    return _EPOCH + timedelta(microseconds=int(seconds * 1_000_000))


def _facts(group: _Group, seconds: Decimal | None) -> AssetFacts:
    """The facts of the group's assets that have this ``read_at``."""
    return AssetFacts(
        asset_id=_SOME,
        source_id=group.source_id,
        connector_type=group.connector_type,
        source_enabled=group.enabled,
        deleted=group.deleted,
        evidence_id=_SOME if group.has_evidence else None,
        status=group.status,
        principals=None if group.principals is None else tuple(group.principals),
        read_at=_time(seconds),
    )


def _all_visible(
    subject: Subject, scope: EffectiveScope, group: _Group, now: datetime, freshness: Freshness
) -> bool:
    """Whether the current revision of the group's assets is ``fetched`` and the rule finds them
    visible at both ends."""
    try:
        return group.fetched is True and all(
            permission_policy.decide(
                subject, scope, _facts(group, end), now, freshness=freshness
            ).visible
            for end in {group.earliest, group.latest}  # one, when it is the same time
        )
    except Exception:
        return False


async def whole_sets(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    sets: Sequence[Sequence[UUID]],
    *,
    freshness: Freshness,
    clock: Clock = _utc_now,
) -> frozenset[int]:
    """The indexes of the ``sets`` in which every id is a live asset whose current revision is
    ``fetched`` and which ``subject`` may see within ``scope`` now.

    An empty set, an unknown id and anything that is not exactly a ``UUID`` make a set not whole. An
    id may occur twice, in one set or in several. A pair that ``answers_for`` refuses, or a scope
    without sources, gives the empty answer before any read: that follows from who asks.

    **For anybody else a statement is always sent,** over empty arrays when there is nothing to
    decide. PostgreSQL locks every table it names, so a table that cannot be read fails the call
    whatever the sources hold, and the failure tells nothing of it (M08-24 decision 5)."""
    if not answers_for(subject, scope) or not scope.sources:
        return frozenset()
    given = {
        index: len(ids)
        for index, ids in enumerate(sets)
        if ids and all(type(one) is UUID for one in ids)
    }
    positions = [index for index, size in given.items() for _ in range(size)]
    wanted = [one for index in given for one in sets[index]]
    groups: list[_Group] = []
    for first in range(0, max(len(wanted), 1), MAX_IDS):
        piece = slice(first, first + MAX_IDS)
        # Not prepared: a plan kept for arrays of any size would expect few ids.
        cursor = await conn.execute(
            _GROUPS.encode(), (positions[piece], wanted[piece]), prepare=False, binary=True
        )
        groups += [_Group(*row) for row in await cursor.fetchall()]
    now = clock()
    seen: Counter[int] = Counter()
    for group in groups:
        if _all_visible(subject, scope, group, now, freshness):
            seen[group.position] += group.size
    return frozenset(index for index, size in given.items() if seen[index] == size)
