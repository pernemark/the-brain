"""A short-lived cache of permission decisions (spec D5: cached decisions obey the same rule).

A decision is keyed on everything it depends on: a digest of the subject's principals, a digest
of the scope (its sources and principals), the asset id, the current evidence id, the deletion
marker, whether the source is enabled, and the freshness window that applied to the decision (the
window of the asset's connector type). New evidence, a deletion, a restore or a disabled source
changes the key, so it misses; a caller with a shorter window never gets a decision made under a
longer one. Digests are SHA-256 over a length-prefixed encoding of the sorted
values, so two different principal sets never share a key, whatever their concatenation looks like.

An entry lives at most ``min(max_seconds, remaining freshness of its evidence)``: a cached decision
never outlives the evidence window it was decided under. ``facts_unavailable`` is never stored.
Keys hold digests and ids only, never a principal.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from brain.core.principals import Principal
from brain.permissions.permission_policy import AssetFacts, Decision, Freshness
from brain.permissions.scope_policy import EffectiveScope

DEFAULT_MAX_ENTRIES = 100_000


def _digest(parts: Iterable[bytes]) -> bytes:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(len(part).to_bytes(8, "big"))
        hasher.update(part)
    return hasher.digest()


def principals_digest(principals: Iterable[Principal]) -> bytes:
    """SHA-256 over the sorted principal strings, each prefixed with its length."""
    return _digest(sorted(p.value.encode("utf-8") for p in principals))


def scope_digest(scope: EffectiveScope) -> bytes:
    sources = sorted(source.bytes for source in scope.sources)
    return _digest([b"sources", *sources, b"principals", principals_digest(scope.principals)])


@dataclass(frozen=True)
class CacheKey:
    principals: bytes
    scope: bytes
    asset_id: UUID
    evidence_id: UUID | None
    deleted: bool
    source_enabled: bool
    window: timedelta


def key_for(
    principals: Iterable[Principal],
    scope: EffectiveScope,
    facts: AssetFacts,
    freshness: Freshness,
) -> CacheKey:
    return CacheKey(
        principals_digest(principals),
        scope_digest(scope),
        facts.asset_id,
        facts.evidence_id,
        facts.deleted,
        facts.source_enabled,
        freshness.window(facts.connector_type),
    )


class DecisionCache:
    """In-process, bounded, oldest-first eviction. ``max_seconds`` 0 disables it."""

    def __init__(self, max_seconds: int, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        if type(max_seconds) is not int or max_seconds < 0 or max_entries < 1:
            raise ValueError("cache lifetime and size must be non-negative whole numbers")
        self._max = timedelta(seconds=max_seconds)
        self._max_entries = max_entries
        self._entries: OrderedDict[CacheKey, tuple[Decision, datetime, datetime]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, key: CacheKey, now: datetime) -> Decision | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        decision, stored_at, expires_at = entry
        # A clock that went back is treated like expiry: the entry is not trusted.
        if not stored_at <= now < expires_at:
            del self._entries[key]
            return None
        return decision

    def put(self, key: CacheKey, decision: Decision, now: datetime, fresh_for: timedelta) -> None:
        """Keep ``decision`` until ``now + min(max_seconds, fresh_for)``; nothing if that is not
        after ``now`` or the decision is ``facts_unavailable``."""
        lifetime = min(self._max, fresh_for)
        if lifetime <= timedelta(0) or decision.reason == "facts_unavailable":
            self._entries.pop(key, None)
            return
        self._entries[key] = (decision, now, now + lifetime)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()
