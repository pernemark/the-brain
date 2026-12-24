"""What the bucket check counts, and when it refuses (``docs/work/M12-32.md`` decision 5). Pure.

Two mistakes must do no harm. With another or an empty bucket the check would empty the ledger.
With an empty or foreign ledger it would give rows to objects that are somebody's live content, and
the next purge would delete them for good.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

MISSING_LIMIT: Final = 10
UNKNOWN_LIMIT: Final = 10
MISSING_REFUSAL: Final = "too many objects are missing"
UNKNOWN_REFUSAL: Final = "too many objects have no row"


@dataclass
class Counts:
    """One pass over the bucket and the ledger."""

    objects: int = 0
    rows: int = 0
    adopted: int = 0  # the first pass: the objects that have no row
    lost_results: int = 0
    lost_sources: int = 0
    lost_unused: int = 0
    foreign: int = 0
    old_rows: int = 0  # at least `BLOB_GRACE` old; not shown
    known: int = 0  # objects that have a row, of any age; not shown

    @property
    def lost(self) -> int:
        """The old rows without an object: what the check deletes."""
        return self.lost_results + self.lost_sources + self.lost_unused

    def add_lost(self, source: bool, result: bool) -> None:
        """A blob that a revision names is not made again, so it counts as a lost source."""
        if source:
            self.lost_sources += 1
        elif result:
            self.lost_results += 1
        else:
            self.lost_unused += 1

    def shown(self) -> dict[str, int]:
        return {
            "objects": self.objects,
            "rows": self.rows,
            "adopted": self.adopted,
            "lost_results": self.lost_results,
            "lost_sources": self.lost_sources,
            "lost_unused": self.lost_unused,
            "foreign": self.foreign,
        }


def row_limit(old_rows: int) -> int:
    """The most rows a run deletes without the flag: the larger of 10 and one in ten."""
    return max(MISSING_LIMIT, old_rows // 10)


def missing_refused(first: Counts) -> bool:
    """The bucket holds no blob at all and a row would go, or more rows than the limit would."""
    empty_bucket = first.objects == 0 and first.lost > 0
    too_many = first.lost > row_limit(first.old_rows)
    return empty_bucket or too_many


def unknown_refused(first: Counts) -> bool:
    """No object has a row and there is one, or more than 10 have none. No share of the whole: one
    in ten of a large bucket can be all of a small deployment that shares it."""
    none_known = first.known == 0 and first.adopted > 0
    too_many = first.adopted > UNKNOWN_LIMIT
    return none_known or too_many


def refusals(first: Counts, *, allow_missing: bool, allow_unknown: bool) -> tuple[str, ...]:
    """Why nothing may be written; each flag lifts its own ground alone."""
    found: list[str] = []
    if missing_refused(first) and not allow_missing:
        found.append(MISSING_REFUSAL)
    if unknown_refused(first) and not allow_unknown:
        found.append(UNKNOWN_REFUSAL)
    return tuple(found)
