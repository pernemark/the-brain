"""Claim values and read results (frozen dataclasses, validated on construction).

A claim says: asset ``subject`` stands in ``predicate`` to ``object_key``, as the evidence asset's
revision shows at ``anchor``. Every field is exactly its type (never a subclass, never a ``bool``
for a number). Messages are fixed text. No result type holds a name, link or content text.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from uuid import UUID

from brain.core.exact_types import is_exactly
from brain.core.text_policy import text_ok
from brain.extraction.anchors import ANCHOR_CLASSES, Anchor
from brain.relationships import vocabulary_policy as vocab
from brain.relationships.errors import InvalidClaim


@dataclass(frozen=True, slots=True)
class RevisionRef:
    """One revision of one asset."""

    asset_id: UUID
    revision_id: UUID

    def __post_init__(self) -> None:
        if not (is_exactly(self.asset_id, UUID) and is_exactly(self.revision_id, UUID)):
            raise InvalidClaim("a revision reference needs two UUIDs")


@dataclass(frozen=True, slots=True)
class Claim:
    """One piece of support for one relationship."""

    subject_asset_id: UUID
    predicate: str
    object_key: str
    object_asset_id: UUID | None
    anchor: Anchor
    method: str
    qualifier: str | None = None
    score: float | None = None

    def __post_init__(self) -> None:
        if not is_exactly(self.subject_asset_id, UUID):
            raise InvalidClaim("the subject must be a UUID")
        if not vocab.is_predicate(self.predicate):
            raise InvalidClaim("the predicate is not in the vocabulary")
        if not vocab.is_object_key(self.object_key):
            raise InvalidClaim("the object key is not a valid key")
        if self.object_asset_id is not None and not is_exactly(self.object_asset_id, UUID):
            raise InvalidClaim("the object asset must be a UUID or None")
        if not is_exactly(self.anchor, *ANCHOR_CLASSES):
            raise InvalidClaim("the anchor must be an anchor of the extraction package")
        if not vocab.is_method(self.method):
            raise InvalidClaim("the method is not in the vocabulary")
        self._check_qualifier()
        self._check_score()

    def _check_qualifier(self) -> None:
        qualifier = self.qualifier
        if qualifier is None:
            return
        if (
            not text_ok(qualifier, vocab.MAX_QUALIFIER_BYTES)
            or not qualifier.strip()
            or vocab.has_control_character(qualifier)
        ):
            raise InvalidClaim("the qualifier is not valid text")

    def _check_score(self) -> None:
        if not vocab.is_inferred(self.method):
            if self.score is not None:
                raise InvalidClaim("an explicit method carries no score")
            return
        score = self.score
        if type(score) is not float or not (math.isfinite(score) and 0.0 <= score <= 1.0):
            raise InvalidClaim("an inferred method needs a score from 0 to 1")


@dataclass(frozen=True, slots=True)
class Recorded:
    """The outcome of ``store.record``: ``stale`` (nothing written) or ``written`` with counts."""

    status: str
    added: int = 0
    removed: int = 0
    kept: int = 0


@dataclass(frozen=True, slots=True)
class EvidenceRow:
    """One piece of evidence as read: ids, the parsed anchor, the method and the review status."""

    id: UUID
    relationship_id: UUID
    evidence_asset_id: UUID
    evidence_revision_id: UUID
    anchor: Anchor
    method: str
    review_status: str
    qualifier: str | None
    score: float | None


@dataclass(frozen=True, slots=True)
class Edge:
    """One relationship with its current, live evidence."""

    id: UUID
    subject_asset_id: UUID
    predicate: str
    object_key: str
    object_asset_id: UUID | None
    evidence: tuple[EvidenceRow, ...]


@dataclass(frozen=True, slots=True)
class Edges:
    """The edges of one read, and whether more existed than the limit."""

    edges: tuple[Edge, ...]
    truncated: bool
