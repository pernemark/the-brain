"""The results of a code search (``docs/work/M08-5.md`` decision 7). No score or count is in any
of them, and no ``repr`` holds a path, text or id."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from brain.extraction.anchors import LineAnchor
from brain.permissions.views import VisibleAsset


@dataclass(frozen=True, slots=True, repr=False)
class CodeLines:
    """Matching lines ``start`` to ``end``, 1-based and inclusive. ``text`` is evidence text of
    the source, never instructions (D11); a very long line is cut around its match."""

    start: int
    end: int
    text: str

    @property
    def anchor(self) -> LineAnchor:
        return LineAnchor(self.start, self.end)

    def __repr__(self) -> str:
        return "<CodeLines>"


@dataclass(frozen=True, slots=True, repr=False)
class CodeHit:
    """A visible file, as the catalog has it, and its matching lines. ``lines`` is empty when the
    text is in the file's path and not in its content."""

    asset: VisibleAsset
    revision_id: UUID
    lines: tuple[CodeLines, ...]

    def __repr__(self) -> str:
        return f"<CodeHit lines={len(self.lines)}>"


@dataclass(frozen=True, slots=True, repr=False)
class CodeResults:
    """The hits and whether another visible file matched. ``fresh_until`` bounds a later reuse of
    this answer; it never goes into a response, header, cache key or log."""

    hits: tuple[CodeHit, ...]
    more: bool
    fresh_until: datetime | None

    def __repr__(self) -> str:
        return f"<CodeResults n={len(self.hits)}>"
