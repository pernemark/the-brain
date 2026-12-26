"""The permission rule: may this subject see this asset now? (spec D5, D13, ADR 0003 rule 2).

This module is the single definition of the rule and does no I/O. ``brain.permissions.evaluator``
reads the facts from the catalog and applies :func:`decide`; nothing else in the code base decides
who may see content.

An asset is visible only when every one of these holds, checked in this order, and the first that
fails gives the reason:

1. ``deleted``: the asset is not deleted (a tombstone is always deleted);
2. ``no_evidence``: it has current evidence (``assets.current_evidence_id`` is not null);
3. ``evidence_unknown``: that evidence has status ``known``, a timezone-aware ``read_at`` that is
   not after ``now``, and principals that all parse (``brain.core.principals``);
4. ``evidence_stale``: ``now - read_at`` is strictly less than the freshness window of the
   source's connector type (so a window of 0 makes every read stale at once, and evidence exactly
   one window old is stale);
5. ``out_of_scope``: the asset's source is enabled and in ``scope.sources``;
6. ``no_grant``: the evidence holds ``public`` or one of ``subject.principals``.

Principals are compared by exact equality of the parsed value. Nothing here normalises case,
Unicode form, compatibility forms or whitespace: ``github:team/X`` never matches
``github:team/x``. Anything unexpected (a wrong type, a naive datetime, an unknown status) fails
closed with the matching reason; :func:`decide` never raises on its facts.

Freshness also bounds silent changes: a permission change a source makes without a change event
is caught only by reconcile (``docs/work/M02-5.md``), so until reconcile reads the item again the
window is the longest time stale evidence can grant access (D13: deletion and revocation take
effect when observed; until then the window bounds exposure).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from brain.core.principals import PUBLIC, InvalidPrincipal, Subject, parse_principal
from brain.permissions.scope_policy import EffectiveScope

Reason = Literal[
    "visible",
    "deleted",
    "no_evidence",
    "evidence_unknown",
    "evidence_stale",
    "out_of_scope",
    "no_grant",
    "facts_unavailable",
]
KNOWN = "known"
# The widest freshness window, the bound ``brain.config`` enforces on the settings (366 days), so
# the rule can never be built with a window that overflows a ``datetime``.
MAX_WINDOW_SECONDS = 366 * 86_400


@dataclass(frozen=True)
class Decision:
    """``visible`` is True only with reason ``visible``; every other reason is invisible."""

    visible: bool
    reason: Reason


VISIBLE = Decision(True, "visible")


def invisible(reason: Reason) -> Decision:
    return Decision(False, reason)


@dataclass(frozen=True)
class Freshness:
    """Freshness windows in seconds: ``default_seconds`` unless a connector type has an override."""

    default_seconds: int
    overrides: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = [self.default_seconds, *self.overrides.values()]
        if any(type(value) is not int or not 0 <= value <= MAX_WINDOW_SECONDS for value in values):
            raise ValueError("freshness windows are whole seconds from 0 to 366 days")
        if any(type(key) is not str for key in self.overrides):
            raise ValueError("freshness overrides are keyed by connector type")
        object.__setattr__(self, "overrides", MappingProxyType(dict(self.overrides)))

    def window(self, connector_type: str) -> timedelta:
        return timedelta(seconds=self.overrides.get(connector_type, self.default_seconds))


@dataclass(frozen=True)
class AssetFacts:
    """What the catalog holds about one asset, as read for a decision.

    ``evidence_id`` is ``assets.current_evidence_id``; ``status``, ``principals`` and ``read_at``
    belong to that row (all None when there is none). Only current evidence is ever read here.
    """

    asset_id: UUID
    source_id: UUID
    connector_type: str
    source_enabled: bool
    deleted: bool
    evidence_id: UUID | None
    status: str | None
    principals: tuple[str, ...] | None
    read_at: datetime | None

    def __repr__(self) -> str:
        return f"<AssetFacts {self.asset_id}>"  # principals stay out of logs


def _aware(value: object) -> bool:
    return type(value) is datetime and value.utcoffset() is not None


def _granted(principals: tuple[str, ...] | None) -> frozenset[str] | None:
    """The evidence principals as parsed values, or None when any is malformed."""
    if type(principals) is not tuple:
        return None
    try:
        return frozenset(parse_principal(value).value for value in principals)
    except InvalidPrincipal:
        return None


def _held(subject: Subject) -> frozenset[str] | None:
    if type(subject) is not Subject:
        return None
    return frozenset(principal.value for principal in subject.principals)


def _named(subject: Subject, granted: frozenset[str]) -> bool:
    held = _held(subject)
    return held is not None and (PUBLIC in granted or bool(held & granted))


def names(subject: Subject, principals: tuple[str, ...] | None) -> bool:
    """Whether evidence with these ``principals`` names ``subject``: point 6 of the rule alone,
    and False when one of them is malformed. It is not a decision about an asset:
    ``brain.permissions.revision_facts`` asks it of the evidence of an older revision, beside
    :func:`decide`. Never raises."""
    granted = _granted(principals)
    return granted is not None and _named(subject, granted)


def remaining(facts: AssetFacts, now: datetime, freshness: Freshness) -> timedelta:
    """How long the evidence stays fresh after ``now`` (zero or less when it is not fresh).

    A ``read_at`` after ``now``, or a time that cannot be computed (near the end of the
    ``datetime`` range), is no remaining freshness. Never raises.
    """
    if not _aware(now) or not _aware(facts.read_at) or facts.read_at is None:
        return timedelta(0)
    if facts.read_at > now:
        return timedelta(0)
    try:
        return facts.read_at + freshness.window(facts.connector_type) - now
    except OverflowError:
        return timedelta(0)


def decide(
    subject: Subject,
    scope: EffectiveScope,
    facts: AssetFacts,
    now: datetime,
    *,
    freshness: Freshness,
) -> Decision:
    """Whether ``subject`` may see the asset of ``facts`` at ``now``, with the reason."""
    if type(facts) is not AssetFacts or facts.deleted is not False:
        return invisible("deleted")
    if facts.evidence_id is None:
        return invisible("no_evidence")
    granted = _granted(facts.principals)
    if (
        facts.status != KNOWN
        or granted is None
        or not _aware(now)
        or not _aware(facts.read_at)
        or facts.read_at is None
        or facts.read_at > now
    ):
        return invisible("evidence_unknown")
    if type(freshness) is not Freshness or remaining(facts, now, freshness) <= timedelta(0):
        return invisible("evidence_stale")
    if (
        type(scope) is not EffectiveScope
        or facts.source_enabled is not True
        or facts.source_id not in scope.sources
    ):
        return invisible("out_of_scope")
    return VISIBLE if _named(subject, granted) else invisible("no_grant")
