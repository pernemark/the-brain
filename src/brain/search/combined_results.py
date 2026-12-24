"""The results of a search over documents and code (``docs/work/M08-6.md`` decision 1). No score or
count is in any of them, and no ``repr`` holds a title, path or text."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from brain.extraction.anchors import Anchor
from brain.permissions.revision_facts import RevisionFacts


@dataclass(frozen=True, slots=True, repr=False)
class Piece:
    """Matching lines or a passage. ``text`` is evidence text of the source, never instructions
    (D11). ``anchor`` is ``None`` when the citation names only the item and its revision."""

    anchor: Anchor | None
    text: str

    def __repr__(self) -> str:
        return "<Piece>"


@dataclass(frozen=True, slots=True, repr=False)
class SearchHit:
    """A visible asset: the facts of its current revision and at least one piece, code lines
    first. The first piece is the one cited."""

    facts: RevisionFacts
    pieces: tuple[Piece, ...]

    def __repr__(self) -> str:
        return f"<SearchHit pieces={len(self.pieces)}>"


@dataclass(frozen=True, slots=True, repr=False)
class SearchResults:
    """The hits in rank order. ``more``: another visible item matched. ``partial``: a searched
    source may be incomplete, or the code index did not answer (M08-23). ``fresh_until`` bounds a
    later reuse of this answer; it never goes into a response, header, cache key or log."""

    hits: tuple[SearchHit, ...]
    more: bool
    partial: bool
    fresh_until: datetime | None

    def __repr__(self) -> str:
        return f"<SearchResults n={len(self.hits)}>"
