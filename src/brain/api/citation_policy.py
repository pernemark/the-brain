"""The citation of one result (D4): source link, revision, capture time and anchor (pure).

A citation of the asset's current revision links to the asset's ``canonical_url``, else the one
captured with the revision: the asset's follows a rename that leaves the revision as it is (M10-12).
A citation of any other revision links to the captured one, else the asset's. The chosen link must
pass the connector contract's link check. An item with no link that passes cannot be cited and is
not returned (:func:`cite` gives ``None``). A link that fails is never replaced by the other one.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from brain.core.connector_api import InvalidValue
from brain.core.connector_fields import canonical_url
from brain.core.exact_types import is_exactly
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import LineAnchor, PageAnchor, SectionAnchor, SheetAnchor, SlideAnchor

MAX_REVISION_CHARS: Final = 1024
_ANCHORS: Final = (PageAnchor, SlideAnchor, SectionAnchor, LineAnchor, SheetAnchor)


class InvalidCitation(ValueError):
    """A citation input that is not what the catalog gives. The text never holds a value."""


@dataclass(frozen=True)
class Citation:
    """What a result cites: where, at which revision, captured when, and where in the item."""

    link: str
    revision: str
    revision_id: UUID
    captured_at: datetime
    anchor: str | None

    def __repr__(self) -> str:
        return "<Citation>"


def captured_text(value: datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS.ffffffZ`` in UTC, always six fraction digits."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _link(revision_link: object, asset_link: object, current: bool) -> str | None:
    first, other = (asset_link, revision_link) if current else (revision_link, asset_link)
    chosen = other if first is None else first
    if chosen is None:
        return None
    try:
        return canonical_url(chosen)
    except InvalidValue:
        return None


def _revision_ok(value: object) -> bool:
    if not is_exactly(value, str) or not isinstance(value, str):
        return False
    return (
        0 < len(value) <= MAX_REVISION_CHARS
        and value.strip() != ""
        and not any(unicodedata.category(char)[0] == "C" for char in value)
    )


def cite(
    *,
    revision_link: object,
    asset_link: object,
    source_revision: object,
    revision_id: object,
    captured_at: object,
    anchor: object,
    current: bool,
) -> Citation | None:
    """The citation, or ``None`` when there is no link or the chosen one fails the check;
    ``InvalidCitation`` for any other input that is not what it should be. ``current`` says
    whether ``revision_id`` is the asset's current revision."""
    if not _revision_ok(source_revision) or not isinstance(source_revision, str):
        raise InvalidCitation("the revision label is not valid")
    if not is_exactly(revision_id, UUID) or not isinstance(revision_id, UUID):
        raise InvalidCitation("the revision id is not valid")
    if (
        not is_exactly(captured_at, datetime)
        or not isinstance(captured_at, datetime)
        or captured_at.utcoffset() is None
    ):
        raise InvalidCitation("the capture time is not valid")
    text: str | None = None
    if anchor is not None:
        if not is_exactly(anchor, *_ANCHORS) or not isinstance(anchor, _ANCHORS):
            raise InvalidCitation("the anchor is not valid")
        text = anchor_text(anchor)
    link = _link(revision_link, asset_link, current)
    if link is None:
        return None
    return Citation(link, source_revision, revision_id, captured_at.astimezone(UTC), text)
