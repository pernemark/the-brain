"""How many items wait for one question (``docs/work/M12-116.md``; pure).

A source whose request limit comes before a group is asked for gets nothing of its gains written
(``docs/work/M12-100.md`` decision 8), so the later attempts of a job start with smaller groups:
50, 12, 3, 1, 1, by the number of the attempt, whatever the earlier one failed for. Each group that
is written without a limit doubles the size of the next one, up to ``MOST``, so an attempt that
writes its first group loses at most the last one.

The size is that of a whole round: the first read of the permissions, the second and the question
are for the same items. The first attempt reads the permissions as the connector takes them
(``MAX_EVIDENCE_GROUP``) and asks for ``MOST``; a later one reads no more than what it asks for.

Only how many are asked together is decided here. Nothing here decides who sees anything.
"""

from __future__ import annotations

from brain.core.connector_evidence_group import MAX_EVIDENCE_GROUP
from brain.core.connector_still_gives import MAX_STILL_GIVES

MOST = MAX_STILL_GIVES


class GroupSize:
    """The size of one attempt of a job."""

    def __init__(self, attempt: int) -> None:
        self._first_attempt = attempt <= 1
        self.size = max(1, MOST // 4 ** max(attempt - 1, 0))

    def room(self, waiting: int) -> int:
        """For how many more items the permissions may be read in one call, with ``waiting`` read
        and not yet asked for (fewer than ``size``)."""
        return MAX_EVIDENCE_GROUP if self._first_attempt else self.size - waiting

    def written(self) -> None:
        """A group was asked for and written, and no limit was met."""
        self.size = min(MOST, 2 * self.size)
