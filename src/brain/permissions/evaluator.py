"""Permission decisions over the catalog (spec D5, D13, section 5; ADR 0003 rule 2).

The evaluator reads the facts of a decision from PostgreSQL in one query and applies the single
rule, ``permission_policy.decide``; it never decides anything itself. Only
``assets.current_evidence_id`` is read: a stored row that never became current and the history in
``asset_revisions.evidence_id`` are never consulted.

Fail closed: any exception while reading facts (a lost connection, a malformed row) gives
``facts_unavailable`` for :func:`decide` and the empty answer for :func:`visible` and
:func:`visible_until`, never an error a caller could mistake for an allow. Only the error class
is logged.

Entitlements are built here, one function per caller kind, from the sources enabled at the time
of the call (:func:`enabled_source_ids`), so a disabled or deleted source drops out at once:

- a user: the enabled sources and ``Subject("user", ...).principals``, or the empty entitlement
  when the mapping provider returned nothing (the subject holds only its own principal);
- a service identity: its stored sources intersected with the enabled sources, and
  ``identity.subject().principals``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.config import Settings
from brain.core.principals import Subject
from brain.core.service_identities import ServiceIdentity
from brain.permissions import permission_policy
from brain.permissions.decision_cache import DecisionCache, key_for
from brain.permissions.permission_policy import AssetFacts, Decision, Freshness, invisible
from brain.permissions.scope_policy import EMPTY_ENTITLEMENT, EffectiveScope, Entitlement

_log = logging.getLogger(__name__)

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

# The joins of a decision's facts: the asset, its source, its collection and its current evidence
# row (joined on both the evidence id and the asset id, so a pointer can only ever name the asset's
# own evidence). ``gone.deleted`` also holds for an item of a retired collection, and for one whose
# collection row cannot be found (fail closed, D5); an asset without a collection is never retired
# (M12-12). ``set_visibility`` groups the same text, so the two cannot read different facts.
FACTS_FROM: Final = (
    "FROM assets a JOIN sources s ON s.id = a.source_id "
    "LEFT JOIN collections col ON col.id = a.collection_id AND col.source_id = a.source_id "
    "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id AND e.asset_id = a.id "
    "CROSS JOIN LATERAL (SELECT a.deleted_at IS NOT NULL OR col.retired_at IS NOT NULL "
    "OR (a.collection_id IS NOT NULL AND col.id IS NULL) AS deleted) gone "
)
_FACTS = (
    "SELECT a.id, a.source_id, s.connector_type, s.enabled, gone.deleted, "
    "a.current_evidence_id, e.status, e.principals, e.read_at "
    f"{FACTS_FROM}WHERE a.id = ANY(%s)"
)
# The set-based form keeps only live assets of enabled sources in scope; the rule is still
# applied to every row it returns.
_VISIBLE_FACTS = _FACTS + " AND a.deleted_at IS NULL AND s.enabled AND a.source_id = ANY(%s)"


def freshness_from_settings(settings: Settings) -> Freshness:
    return Freshness(settings.permission_freshness_seconds, settings.permission_freshness)


def cache_from_settings(settings: Settings) -> DecisionCache:
    return DecisionCache(settings.permission_cache_seconds)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _facts(row: tuple[Any, ...]) -> AssetFacts:
    asset_id, source_id, connector_type, enabled, deleted, evidence_id, status, principals, at = row
    return AssetFacts(
        asset_id=asset_id,
        source_id=source_id,
        connector_type=connector_type,
        source_enabled=enabled,
        deleted=deleted,
        evidence_id=evidence_id,
        status=status,
        principals=None if principals is None else tuple(principals),
        read_at=at,
    )


async def _read(conn: Conn, query: str, params: tuple[Any, ...]) -> list[AssetFacts]:
    cursor = await conn.execute(query.encode(), params)
    return [_facts(row) for row in await cursor.fetchall()]


async def facts_for(conn: Conn, asset_ids: Collection[UUID]) -> list[AssetFacts]:
    """The facts of ``asset_ids`` as the rule reads them, deleted assets included (one row per id
    that exists). Unlike the decisions, a failure raises: this is for
    ``brain.permissions.index_terms`` only, whose indexing job fails and is retried."""
    return await _read(conn, _FACTS, (list(asset_ids),))


def _apply(
    subject: Subject,
    scope: EffectiveScope,
    facts: AssetFacts,
    now: datetime,
    freshness: Freshness,
    cache: DecisionCache | None,
) -> Decision:
    if cache is None:
        return permission_policy.decide(subject, scope, facts, now, freshness=freshness)
    key = key_for(subject.principals, scope, facts, freshness)
    cached = cache.get(key, now)
    if cached is not None:
        return cached
    decision = permission_policy.decide(subject, scope, facts, now, freshness=freshness)
    cache.put(key, decision, now, permission_policy.remaining(facts, now, freshness))
    return decision


def _unavailable(exc: Exception) -> None:
    _log.warning("permission facts unavailable: %s", type(exc).__name__)


async def decide(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    asset_id: UUID,
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
) -> Decision:
    """Whether ``subject`` may see ``asset_id`` within ``scope`` now. An unknown id is
    ``no_evidence``; any failure is ``facts_unavailable``. Never raises."""
    try:
        if type(asset_id) is not UUID:
            return invisible("no_evidence")
        found = await _read(conn, _FACTS, ([asset_id],))
        if len(found) != 1 or found[0].asset_id != asset_id:
            return invisible("no_evidence")
        return _apply(subject, scope, found[0], clock(), freshness, cache)
    except Exception as exc:
        _unavailable(exc)
        return invisible("facts_unavailable")


async def visible_until(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    asset_ids: Iterable[UUID],
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
) -> dict[UUID, datetime]:
    """For each id in ``asset_ids`` that ``subject`` may see within ``scope`` now, the end of its
    evidence's freshness (``read_at`` plus the window of its connector type). Unknown ids are left
    out; any failure gives the empty dict. Never raises."""
    try:
        wanted = {value for value in asset_ids if type(value) is UUID}
        sources = list(scope.sources) if type(scope) is EffectiveScope else []
        if not wanted or not sources:
            return {}
        found = await _read(conn, _VISIBLE_FACTS, (list(wanted), sources))
        now = clock()
        # ``now + remaining`` is exactly ``read_at + window``; a visible decision implies it is
        # computable (the rule found the remaining freshness positive).
        return {
            facts.asset_id: now + permission_policy.remaining(facts, now, freshness)
            for facts in found
            if facts.asset_id in wanted
            and _apply(subject, scope, facts, now, freshness, cache).visible
        }
    except Exception as exc:
        _unavailable(exc)
        return {}


async def visible(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    asset_ids: Iterable[UUID],
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
) -> set[UUID]:
    """The ids in ``asset_ids`` that ``subject`` may see within ``scope`` now: the keys of
    :func:`visible_until`. Unknown ids are left out; any failure gives the empty set. Never
    raises."""
    until = await visible_until(
        conn, subject, scope, asset_ids, freshness=freshness, cache=cache, clock=clock
    )
    return set(until)


async def enabled_source_ids(conn: Conn) -> frozenset[UUID]:
    """The sources enabled for the deployment now. A disabled or deleted source is not in it."""
    cursor = await conn.execute(b"SELECT id FROM sources WHERE enabled")
    return frozenset(UUID(str(row[0])) for row in await cursor.fetchall())


async def user_entitlement(conn: Conn, subject: Subject) -> Entitlement:
    """A user's entitlement: the enabled sources and the subject's principals.

    ``subject`` is ``Subject("user", identity, mapped)`` with ``mapped`` from
    ``brain.core.identity.map_principals``. When the mapping was empty (the subject holds only its
    own principal) the directory does not know the user and the entitlement is empty.
    """
    if type(subject) is not Subject or subject.kind != "user":
        raise ValueError("a user entitlement needs a user subject")
    if subject.principals == {subject.own_principal}:
        return EMPTY_ENTITLEMENT
    return Entitlement(await enabled_source_ids(conn), subject.principals)


async def service_entitlement(conn: Conn, identity: ServiceIdentity) -> Entitlement:
    """A service identity's entitlement: its stored sources that are enabled now, and the
    principals of ``identity.subject()`` (its own ``service:name/<name>`` included)."""
    if type(identity) is not ServiceIdentity:
        raise ValueError("a service entitlement needs a service identity")
    enabled = await enabled_source_ids(conn)
    return Entitlement(frozenset(identity.sources) & enabled, identity.subject().principals)
