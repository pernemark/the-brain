"""Permission filter terms of the search index (spec D5, D6; ``docs/work/M08-2.md`` D-a to D-g).

Pure: no I/O. The index is derived and never the permission authority. Its terms only narrow the
candidates of a query; every hit is then verified against the catalog
(``brain.permissions.hit_verification``). A bug here can cost recall, never leak.

- :class:`IndexTerms`: the five fields an index document carries (:meth:`IndexTerms.fields`).
- :func:`terms_for`: the terms of one asset, from the facts the rule reads.
- :class:`QueryFilter` and :func:`query_filter`: what a query requires of a document.
- :func:`matches`: the reference semantics of that filter. Search code reproduces it exactly in
  the index's query language; its tests compare the two.

Terms are opaque digests of principals (:func:`principal_term`): an exact match whatever an
analyser or normaliser does, and no principal name in a derived store. ``public`` is a principal
like any other, and every query filter holds its term.

Fail closed. Evidence that is missing, not ``known``, read at a naive time or after ``now``, or
holding a principal that does not parse gives empty terms and ``fresh_until_ms == 0``: such a
document matches nothing. A deleted asset gets no terms at all (``None``). A document with a
missing field, a wrong type or another :data:`TERMS_VERSION` never matches. A query filter is
built only for the pair ``scope_policy.answers_for`` accepts, with at least one source and an
aware ``now``; otherwise there is no filter, and no query runs.

A change to the digest, the field names or their meaning bumps :data:`TERMS_VERSION`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from brain.core.principals import PUBLIC, InvalidPrincipal, Subject, parse_principal
from brain.permissions.permission_policy import KNOWN, AssetFacts, Freshness
from brain.permissions.scope_policy import EffectiveScope, answers_for

TERMS_VERSION: Final = 1
FIELD_VERSION: Final = "perm_version"
FIELD_TERMS: Final = "perm_terms"
FIELD_SOURCE: Final = "perm_source"
FIELD_EVIDENCE: Final = "perm_evidence"
FIELD_FRESH_UNTIL: Final = "perm_fresh_until"
# The OpenSearch default ``index.max_terms_count``: the most values one ``terms`` query may hold.
MAX_QUERY_TERMS: Final = 65_536

_TERM_PREFIX: Final = "p1:"
_TERM_DOMAIN: Final = b"brain-index-principal-v1\x00"
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND: Final = timedelta(milliseconds=1)


def principal_term(value: str) -> str:
    """The index term of a principal: ``p1:`` and the lower-case hex SHA-256 of the domain string
    ``brain-index-principal-v1`` and a zero byte, then the principal's UTF-8 bytes. Nothing is
    normalised. Raises ``InvalidPrincipal`` (fixed text) for a value that is not a principal."""
    principal = parse_principal(value).value
    return _TERM_PREFIX + hashlib.sha256(_TERM_DOMAIN + principal.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IndexTerms:
    """The permission fields of one index document. ``terms`` is sorted and unique."""

    version: int
    terms: tuple[str, ...]
    source: UUID
    evidence: UUID | None
    fresh_until_ms: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "terms", tuple(sorted(set(self.terms))))

    def fields(self) -> dict[str, object]:
        """The fields as stored: canonical UUID text, ``perm_evidence`` left out when ``None``."""
        stored: dict[str, object] = {
            FIELD_VERSION: self.version,
            FIELD_TERMS: list(self.terms),
            FIELD_SOURCE: str(self.source),
            FIELD_FRESH_UNTIL: self.fresh_until_ms,
        }
        if self.evidence is not None:
            stored[FIELD_EVIDENCE] = str(self.evidence)
        return stored

    def __repr__(self) -> str:
        return f"<IndexTerms source={self.source} {len(self.terms)} terms>"


def _aware(value: object) -> bool:
    return type(value) is datetime and value.utcoffset() is not None


def _epoch_ms(value: datetime) -> int:
    """Whole milliseconds since the epoch, rounded down."""
    return (value - _EPOCH) // _MILLISECOND


def _principals(values: object) -> tuple[str, ...] | None:
    """The evidence principals as their terms' sources, or None when any does not parse."""
    if type(values) is not tuple:
        return None
    try:
        return tuple(sorted({parse_principal(value).value for value in values}))
    except InvalidPrincipal:
        return None


def _fresh_until_ms(read_at: datetime, window: timedelta) -> int:
    """``read_at + window`` in milliseconds (floor), or 0 when it cannot be computed."""
    try:
        return max(_epoch_ms(read_at + window), 0)
    except OverflowError:
        return 0


def terms_for(facts: AssetFacts, freshness: Freshness, now: datetime) -> IndexTerms | None:
    """The index terms of the asset of ``facts``; ``None`` for a deleted asset or anything that
    is not exactly :class:`AssetFacts`. Unusable evidence gives empty terms (see the module text).
    ``now`` serves only to refuse a ``read_at`` after it, as the rule does. Never raises."""
    if type(facts) is not AssetFacts or facts.deleted is not False:
        return None
    if type(facts.source_id) is not UUID:
        return None
    evidence = facts.evidence_id if type(facts.evidence_id) is UUID else None
    empty = IndexTerms(TERMS_VERSION, (), facts.source_id, evidence, 0)
    if evidence is None or facts.status != KNOWN or type(freshness) is not Freshness:
        return empty
    read_at = facts.read_at
    if not _aware(now) or not _aware(read_at) or read_at is None or read_at > now:
        return empty
    principals = _principals(facts.principals)
    if principals is None or type(facts.connector_type) is not str:
        return empty
    fresh_until = _fresh_until_ms(read_at, freshness.window(facts.connector_type))
    terms = tuple(principal_term(value) for value in principals)
    return IndexTerms(TERMS_VERSION, terms, facts.source_id, evidence, fresh_until)


@dataclass(frozen=True)
class QueryFilter:
    """What a query requires of a document: this version, a shared term, one of these sources,
    and an end of freshness after ``fresh_after_ms``. ``repr`` shows the counts only."""

    version: int
    terms: tuple[str, ...]
    sources: tuple[str, ...]
    fresh_after_ms: int

    def __repr__(self) -> str:
        return f"<QueryFilter {len(self.terms)} terms {len(self.sources)} sources>"


def query_filter(subject: Subject, scope: EffectiveScope, now: datetime) -> QueryFilter | None:
    """The filter for ``subject`` within ``scope`` at ``now``: the terms of ``scope.principals``
    and of ``public``, the scope's sources, and ``now`` in milliseconds (floor).

    ``None`` means run no query and give the empty answer: a pair ``answers_for`` refuses, a scope
    without sources, a naive ``now``, or more than :data:`MAX_QUERY_TERMS` terms or sources.
    """
    if not answers_for(subject, scope) or not scope.sources or not _aware(now):
        return None
    if len(scope.principals) + 1 > MAX_QUERY_TERMS or len(scope.sources) > MAX_QUERY_TERMS:
        return None
    terms = {principal_term(principal.value) for principal in scope.principals}
    terms.add(principal_term(PUBLIC))
    if len(terms) > MAX_QUERY_TERMS:
        return None
    sources = tuple(sorted(str(source) for source in scope.sources))
    return QueryFilter(TERMS_VERSION, tuple(sorted(terms)), sources, _epoch_ms(now))


def _stored_terms(value: object) -> frozenset[str] | None:
    """The terms of a stored field: exactly a ``list`` or ``tuple`` of exactly ``str``."""
    if not isinstance(value, list | tuple) or type(value) not in (list, tuple):
        return None
    if any(type(item) is not str for item in value):
        return None
    return frozenset(value)


def matches(fields: Mapping[str, object], query: QueryFilter) -> bool:
    """Whether a document with these stored ``fields`` matches ``query`` (the reference
    semantics). A missing field or any other type is no match. ``perm_evidence`` plays no part."""
    if not isinstance(fields, Mapping) or type(query) is not QueryFilter:
        return False
    version = fields.get(FIELD_VERSION)
    terms = _stored_terms(fields.get(FIELD_TERMS))
    source = fields.get(FIELD_SOURCE)
    fresh_until = fields.get(FIELD_FRESH_UNTIL)
    return (
        type(version) is int
        and version == query.version
        and terms is not None
        and not terms.isdisjoint(query.terms)
        and type(source) is str
        and source in query.sources
        and type(fresh_until) is int
        and fresh_until > query.fresh_after_ms
    )
