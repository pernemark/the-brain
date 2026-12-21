"""The result of ``traversal.related`` (M09-10): frozen values built only from shown data.

Every asset here is a ``VisibleAsset`` that ``verify_hits`` returned in the same call. Each type
has a fixed ``repr`` that names no field, so a log line or an exception text that renders one
shows no key, qualifier, anchor or id. Callers serialise the fields (M10-5 maps them to citations).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from brain.extraction.anchors import Anchor
from brain.permissions.views import VisibleAsset
from brain.relationships.conflict_calc import Conflict


@dataclass(frozen=True, slots=True, repr=False)
class RelatedEvidence:
    """One shown evidence row. ``asset.current_revision_id`` is the evidence revision."""

    id: UUID
    asset: VisibleAsset
    anchor: Anchor
    method: str
    review_status: str
    qualifier: str | None
    score: float | None

    def __repr__(self) -> str:
        return "<RelatedEvidence>"


@dataclass(frozen=True, slots=True, repr=False)
class RelatedEdge:
    """One shown relationship, the hop it was reached at, and its shown evidence in store order.

    ``object_asset_id`` is ``None`` for an unresolved object and for one the run may not see.
    ``inferred`` is true when every shown, non-rejected row has an inferred method.
    """

    id: UUID
    hop: int
    subject_asset_id: UUID
    predicate: str
    object_key: str
    object_asset_id: UUID | None
    evidence: tuple[RelatedEvidence, ...]
    inferred: bool

    def __repr__(self) -> str:
        return "<RelatedEdge>"


@dataclass(frozen=True, slots=True, repr=False)
class Related:
    """The root, every shown endpoint (root first), the shown edges, the conflicts among them,
    whether a further shown edge exists, and the earliest end of freshness of the assets shown.
    ``fresh_until`` bounds any later reuse and is never put in a response."""

    root: VisibleAsset | None
    nodes: tuple[VisibleAsset, ...]
    edges: tuple[RelatedEdge, ...]
    conflicts: tuple[Conflict, ...]
    more: bool
    fresh_until: datetime | None

    def __repr__(self) -> str:
        return "<Related>"


EMPTY: Final = Related(None, (), (), (), False, None)
