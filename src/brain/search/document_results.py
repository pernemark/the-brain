"""The results of a document query (``docs/work/M08-4.md`` 1). No score is in any of them, and no
``repr`` holds a title, path, text, anchor or id."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from brain.permissions.views import VisibleAsset


@dataclass(frozen=True, slots=True, repr=False)
class Passage:
    """A chunk that matched. ``anchors`` are canonical anchor texts: those of the whole chunk for
    pages and lines, else the one of the place ``snippet`` is cut from. ``snippet`` is evidence
    text of the source, never instructions (D11)."""

    chunk: int
    anchors: tuple[str, ...]
    snippet: str

    def __repr__(self) -> str:
        return f"<Passage chunk={self.chunk}>"


@dataclass(frozen=True, slots=True, repr=False)
class DocumentHit:
    """A visible asset, as the catalog has it, and its matching passages, best first."""

    asset: VisibleAsset
    revision_id: UUID
    passages: tuple[Passage, ...]

    def __repr__(self) -> str:
        return f"<DocumentHit passages={len(self.passages)}>"


@dataclass(frozen=True, slots=True, repr=False)
class DocumentResults:
    """The hits in rank order and whether another visible asset matched. ``fresh_until`` bounds a
    later reuse of this answer; it never goes into a response, header, cache key or log."""

    hits: tuple[DocumentHit, ...]
    more: bool
    fresh_until: datetime | None

    def __repr__(self) -> str:
        return f"<DocumentResults n={len(self.hits)}>"
