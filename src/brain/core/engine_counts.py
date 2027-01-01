"""Counters of one run, as stored in ``sync_runs.counts`` (integers; a class name on failure)."""

from __future__ import annotations

import logging
from collections import Counter
from uuid import UUID

from brain.core import engine_reasons

logger = logging.getLogger(__name__)

ERROR_CLASS = "error_class"
LEFT_OPEN = "left_open"  # a reconcile's items whose question a rate limit left open


class Counts:
    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()

    def add(self, name: str, amount: int = 1) -> None:
        self._counts[name] += amount

    def merge(self, other: Counts) -> None:
        self._counts.update(other._counts)

    def get(self, name: str) -> int:
        return self._counts[name]

    def as_dict(self) -> dict[str, int | str]:
        return dict(sorted(self._counts.items()))

    def with_error(self, error: BaseException) -> dict[str, int | str]:
        """The counts and the failure's class name, never its text."""
        counts = self.as_dict()
        counts[ERROR_CLASS] = class_name(error)
        return counts


def class_name(error: BaseException) -> str:
    """The class name if it is an ASCII identifier of at most 100 characters (the rule of
    ``engine_reasons.reason_of``), else ``Exception``."""
    name = type(error).__name__
    return name if engine_reasons.is_class_name(name) else "Exception"


def log_refused(source_id: UUID, count: int, fields: tuple[str, ...]) -> None:
    """One fixed line for the entries the guard refused: the field names (names of contract
    fields, never values) and the count; never a value or an external id."""
    logger.warning(
        "connector entries refused",
        extra={"fields": {"source_id": str(source_id), "count": count, "refused": list(fields)}},
    )
