"""The citation of one result (D4): source link, revision, capture time and anchor (pure).

Every citation links to where the item is now: the asset's ``canonical_url``. The link stored with
a revision (that of its last fetch or listing while it was current, M12-106) can name a place that the reader was never let into (M10-18), so for a revision that is
not the current one it is never given. Only a commit id is taken from it: when both links have the
form of a file, or both that of a commit, at a Git host, the asset's is given at that commit. For
the current revision the stored link takes the place of a missing one of the asset (M10-12).

The chosen link must pass the connector contract's link check. A revision with no link that passes
cannot be cited and is not returned (:func:`cite` gives ``None``). A link that fails is never
replaced by the other one.
"""

from __future__ import annotations

import re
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
# ``<scheme>://<host>/<owner>/<name>/blob/<commit>/<path>`` and ``.../commit/<commit>``. The groups
# are what stands before the commit id, the id and what follows it.
_REPOSITORY: Final = r"https?://[^/?#]+/[^/?#]+/[^/?#]+"
_COMMIT: Final = r"([0-9a-f]{40}|[0-9a-f]{64})"
_COMMIT_PAGE: Final = "/commit/"
_AT_COMMIT: Final = (
    re.compile(rf"({_REPOSITORY}/blob/){_COMMIT}(/[^?#]+)"),
    re.compile(rf"({_REPOSITORY}{_COMMIT_PAGE}){_COMMIT}()"),
)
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


def _at_commit_of(revision_link: object, asset_link: object) -> object:
    """``asset_link``, with the commit of ``revision_link`` if both have one form of a Git host."""
    if (
        is_exactly(revision_link, str)
        and isinstance(revision_link, str)
        and is_exactly(asset_link, str)
        and isinstance(asset_link, str)
    ):
        for form in _AT_COMMIT:
            then, now = form.fullmatch(revision_link), form.fullmatch(asset_link)
            if then is not None and now is not None:
                return f"{now[1]}{then[2]}{now[3]}"
    return asset_link


def _link(revision_link: object, asset_link: object, current: bool) -> str | None:
    if current:
        chosen = revision_link if asset_link is None else asset_link
    else:
        chosen = _at_commit_of(revision_link, asset_link)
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
