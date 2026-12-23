"""When the extract job stops asking an adapter, and when a stall is young (M07-10 decisions 4
and 5). Pure: no I/O."""

from __future__ import annotations

OUTAGE_STOP = 3
STALL_RETRIES = 5


def is_young(attempts: int) -> bool:
    """A stall with this many attempts is still worth a retry of the job within minutes."""
    return attempts < STALL_RETRIES


class Outage:
    """The revisions in a row for which each adapter could not be used, in one run."""

    def __init__(self) -> None:
        self._in_a_row: dict[str, int] = {}

    def answered(self, extractor: str) -> None:
        self._in_a_row.pop(extractor, None)

    def unavailable(self, extractor: str) -> None:
        self._in_a_row[extractor] = self._in_a_row.get(extractor, 0) + 1

    def stopped(self, extractor: str) -> bool:
        """True once the adapter is not to be asked again in this run."""
        return self._in_a_row.get(extractor, 0) >= OUTAGE_STOP
