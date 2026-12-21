"""Counters of one run, as stored in ``sync_runs.counts`` (integers; a class name on failure)."""

from __future__ import annotations

from collections import Counter

ERROR_CLASS = "error_class"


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
    name = type(error).__name__
    return name if type(name) is str and name.isidentifier() else "Exception"
