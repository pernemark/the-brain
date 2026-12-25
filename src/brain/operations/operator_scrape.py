"""What one scrape of ``/metrics`` reads and renders (M12-1 decisions 4 to 8), and the cache of the
rendered body. The check, the snapshot and the bound around it are those of
``brain.operations.operator_read``; the route is in ``brain.operations.app``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta

from brain.config import Settings
from brain.operations import (
    catalog_metrics,
    cost_metrics,
    ingestion_metrics,
    purge_metrics,
)
from brain.operations.exposition_calc import render
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection

Collector = Callable[[], Iterable[object]]
Clock = Callable[[], datetime]

_log = logging.getLogger("brain.operations")


class _Cache:
    """The last rendered body and when it was rendered. Operator-wide; no caller dimension."""

    def __init__(self, seconds: int) -> None:
        self._ttl = timedelta(seconds=seconds)
        self._held: tuple[datetime, str] | None = None

    def __repr__(self) -> str:
        return "<MetricsCache>"

    def get(self, now: datetime) -> str | None:
        """The cached body if it was rendered at most the cache time before ``now``."""
        held = self._held
        if held is None or not held[0] <= now < held[0] + self._ttl:
            return None
        return held[1]

    def put(self, now: datetime, body: str) -> None:
        if self._ttl > timedelta(0):
            self._held = (now, body)


class Scrape:
    """Everything a scrape needs; built once per app. Holds no caller and no credential."""

    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        collectors: Sequence[Collector],
        clock: Clock,
    ) -> None:
        self.reads = reads
        self.collectors = tuple(collectors)
        self.clock = clock
        self.window = settings.operator_run_window_seconds
        self.cache = _Cache(settings.operator_metrics_cache_seconds)
        self.purge_policy_set = settings.purge_retention_seconds is not None

    def __repr__(self) -> str:
        return "<OperatorScrape>"

    async def _read(self, conn: Connection, now: datetime) -> str:
        """The body for ``now``, read on ``conn`` (inside the snapshot, after the check)."""
        cached = self.cache.get(now)
        if cached is not None:
            return cached
        started = time.perf_counter()
        catalog = list(await catalog_metrics.catalog_samples(conn, now, self.window))
        catalog.extend(await ingestion_metrics.ingestion_samples(conn, now, self.window))
        catalog.extend(await cost_metrics.cost_samples(conn, now, self.window))
        catalog.extend(await purge_metrics.purge_samples(conn, self.purge_policy_set))
        collected: list[object] = []
        for collector in self.collectors:
            collected.extend(collector())
        catalog.append((catalog_metrics.SCRAPE_DURATION, (), time.perf_counter() - started))
        families = (
            *catalog_metrics.FAMILIES,
            *ingestion_metrics.FAMILIES,
            *cost_metrics.FAMILIES,
            *purge_metrics.FAMILIES,
        )
        body, dropped = render(families, catalog, collected)
        if dropped:
            _log.warning("metric samples dropped", extra={"fields": {"dropped": dropped}})
        self.cache.put(now, body)
        return body

    async def metrics(self, authorization: list[str], door: str) -> str:
        """The exposition body for an operator, or a fixed 401, 403 or 503."""
        return await self.reads.read(
            authorization, door, lambda conn: self._read(conn, self.clock())
        )
