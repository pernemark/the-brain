"""What the rows of ``sync_runs`` say of a source: one run, and the newest over several kinds (for
``source_overview``, ``docs/work/M13-4.md``). Pure, no I/O."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from brain.core.engine_reasons import is_class_name

UNNAMED_ERROR = "Exception"  # as `engine_counts.class_name`


@dataclass(frozen=True, repr=False)
class Run:
    """One sync or reconcile run: how it went, and the class name of its failure."""

    kind: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    error_class: str | None

    def __repr__(self) -> str:
        return "<Run>"


@dataclass(frozen=True, repr=False)
class Latest:
    """The latest run of one source and kind, and when its latest successful one started, ended."""

    run: Run
    success: tuple[datetime, datetime] | None


def run_of(kind: str, status: str, started: datetime, finished: datetime | None, error: Any) -> Run:
    """The stored error class is checked again: the table may hold what no engine wrote."""
    shown = error if error is None or is_class_name(error) else UNNAMED_ERROR
    return Run(kind, status, started, finished, shown)


def newest(found: Iterable[Latest]) -> tuple[Run | None, datetime | None]:
    """The newest run, and the end of the newest successful run, over several kinds."""
    listed = list(found)
    run = max((each.run for each in listed), key=lambda each: each.started_at, default=None)
    success = max((each.success for each in listed if each.success is not None), default=None)
    return run, None if success is None else success[1]
