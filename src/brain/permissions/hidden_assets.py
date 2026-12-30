"""Which assets of a set are certainly not visible (spec D5; ``docs/work/M10-21.md`` decision 2).

**It only leaves out, and its answer is no verification.** Every asset it does not leave out must
still pass ``brain.permissions.hit_verification.verify_hits`` before anything of it is used.
``brain.relationships.traversal`` is the only module that may import this one
(``tests/permissions/test_hidden_assets_callers.py``). It exists so that what a caller may not see
costs next to nothing: no object is made for an asset that is left out, so the time of an answer
says little about how many there are. PostgreSQL still reads the access list of each of them, so the
time grows with the length of the lists (decision 7).

The rule stays ``permission_policy.decide``, alone. PostgreSQL groups the assets by every fact of
the rule except the asset, its evidence id and ``read_at``, as ``set_visibility`` does, and, in
place of the access list, by whether the list holds ``public`` or one of the subject's principals,
compared exactly as the rule compares them. So the number of groups does not depend on the lists.
The rule is asked with ``(public,)`` for a list that does and ``()`` for one that does not. A list
that does and also holds a malformed principal is therefore kept, and ``verify_hits`` refuses it.
PostgreSQL gives the earliest and the latest ``read_at`` of a group. A group is left out when the
current revision of its assets is not ``fetched``, or when the rule itself shows that none of them
can be visible:

- it refuses the group's facts even with evidence read this moment (no other ``read_at`` helps);
- it refuses the latest ``read_at``, which is not after now (an older one is no fresher);
- the earliest ``read_at`` is after now (the rule refuses every time to come);
- there is no ``read_at``, and it refuses that.

PostgreSQL also splits the groups by whether ``read_at`` is stale, fresh or to come, so that one
fresh asset does not keep stale ones in. The split is for that only: the proofs above use the
times of the group, so a wrong split can only leave out less.

A failure of the query is raised. A group that cannot be decided is kept. Nothing is logged.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, NamedTuple
from uuid import UUID

import psycopg

from brain.core.principals import PUBLIC, Subject
from brain.permissions import permission_policy
from brain.permissions.evaluator import FACTS_FROM
from brain.permissions.permission_policy import AssetFacts, Freshness
from brain.permissions.scope_policy import EffectiveScope, answers_for

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

_ID_BYTES: Final = 16
# The ids come and go as one value of 16 bytes for each, so that nothing is made of an id that is
# left out. Times are seconds since 1970, as in ``set_visibility``.
_GROUPS = (
    "WITH wanted AS (SELECT DISTINCT "
    "encode(substring(%(ids)s::bytea FROM n * 16 + 1 FOR 16), 'hex')::uuid AS id "
    "FROM generate_series(0, octet_length(%(ids)s::bytea) / 16 - 1) AS n) "
    "SELECT a.source_id, s.connector_type, s.enabled, gone.deleted, "
    "a.current_evidence_id IS NOT NULL, e.status, "
    "CASE WHEN e.principals IS NOT NULL THEN EXISTS (SELECT 1 FROM unnest(e.principals) AS p "
    "WHERE p = ANY(%(held)s::text[])) END, r.id IS NOT NULL, "
    "CASE WHEN e.read_at > %(now)s THEN 2 WHEN e.read_at <= %(now)s - make_interval(secs => "
    "coalesce((%(windows)s::jsonb ->> s.connector_type)::int, %(window)s)) THEN 0 ELSE 1 END, "
    "extract(epoch FROM min(e.read_at)), extract(epoch FROM max(e.read_at)), "
    "string_agg(uuid_send(a.id), ''::bytea) "
    f"{FACTS_FROM}"
    "JOIN wanted w ON w.id = a.id "
    "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9"
)
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
# In place of the ids of a group's assets and evidence: the rule does not read which.
_SOME: Final = UUID(int=0)


class _Group(NamedTuple):
    source_id: UUID
    connector_type: str
    enabled: bool
    deleted: bool
    has_evidence: bool
    status: str | None
    named: bool | None  # whether the list holds one of the subject's; null without one
    fetched: bool
    age: int | None  # only splits the groups; not read
    earliest: Decimal | None
    latest: Decimal | None
    assets: bytes


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _time(seconds: Decimal | None) -> datetime | None:
    """``OverflowError`` when no ``datetime`` holds it."""
    if seconds is None:
        return None
    return _EPOCH + timedelta(microseconds=int(seconds * 1_000_000))


def _certainly_not(
    subject: Subject, scope: EffectiveScope, group: _Group, now: datetime, freshness: Freshness
) -> bool:
    """Whether no asset of ``group`` can be visible at ``now``; ``False`` when in doubt."""

    def refused(read_at: datetime | None) -> bool:
        facts = AssetFacts(
            asset_id=_SOME,
            source_id=group.source_id,
            connector_type=group.connector_type,
            source_enabled=group.enabled,
            deleted=group.deleted,
            evidence_id=_SOME if group.has_evidence else None,
            status=group.status,
            principals=None if group.named is None else (PUBLIC,) if group.named else (),
            read_at=read_at,
        )
        return not permission_policy.decide(subject, scope, facts, now, freshness=freshness).visible

    try:
        if group.fetched is False or refused(now):
            return True
        earliest, latest = _time(group.earliest), _time(group.latest)
        if earliest is None or latest is None:
            return refused(None)
        return earliest > now or (latest <= now and refused(latest))
    except Exception:
        return False


async def not_hidden(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    assets: bytes,
    *,
    freshness: Freshness,
    clock: Clock = _utc_now,
) -> frozenset[UUID]:
    """The assets of ``assets`` (16 bytes for each) that are not certainly hidden from
    ``subject`` within ``scope``. An id that no asset has is left out. A pair that ``answers_for``
    refuses, or a scope without sources, gives the empty answer before any read; otherwise the
    statement is sent, over an empty set too."""
    if not answers_for(subject, scope) or not scope.sources:
        return frozenset()
    now = clock()
    params = {
        "ids": assets,
        "now": now,
        "held": [PUBLIC, *(one.value for one in subject.principals)],
        "window": freshness.default_seconds,
        "windows": json.dumps(dict(freshness.overrides)),
    }
    # Never prepared: with a generic plan PostgreSQL does not hash ``held``, and each principal of
    # each list is compared with each of the subject's in turn.
    cursor = await conn.execute(_GROUPS.encode(), params, prepare=False)
    groups = [_Group(*row) for row in await cursor.fetchall()]
    left: set[UUID] = set()
    for group in groups:
        if not _certainly_not(subject, scope, group, now, freshness):
            whole = bytes(group.assets)
            left.update(
                UUID(bytes=whole[at : at + _ID_BYTES]) for at in range(0, len(whole), _ID_BYTES)
            )
    return frozenset(left)
