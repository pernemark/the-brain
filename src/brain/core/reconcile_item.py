"""The reads of one listed item by itself, for ``brain.core.reconcile_read``: its content if it
needs one, and its permissions; for one whose content the store did not take, what can still be
taken away (``docs/work/M12-95.md``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from brain.core.catalog.evidence import CurrentEvidence
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import Source
from brain.core.connector_values import DiscoveredItem
from brain.core.engine_counts import Counts
from brain.core.engine_env import Env
from brain.core.item_reads import DENIED, ERROR, GONE, KNOWN, Read, read_permissions
from brain.core.job_types import read_clock
from brain.core.known_binding import BoundConnector
from brain.core.reconcile_calc import needs_fetch, needs_ingest, only_lost, unconfirmed
from brain.core.reconcile_unit import Unit, Writer
from brain.core.store_refusals import NOT_STORED, Refusals

CONTENT_LOST = "content_lost"  # fetched only because its stored content is lost


@dataclass
class ItemReading:
    """What the reads of one attempt are made with, and the read of one item."""

    env: Env
    w: Writer
    totals: Counts
    connector: BoundConnector
    source: Source
    before: Mapping[str, AssetState]
    evidence: Mapping[UUID, CurrentEvidence]  # by asset id, from the same snapshot
    refusals: Refusals = field(default_factory=Refusals, kw_only=True)

    async def _read(self, item: DiscoveredItem) -> Unit | None:
        ext = item.ref.external_id
        old = self.before.get(ext)
        ingest, recheck = needs_ingest(old, item), unconfirmed(old, item)
        fetch = None
        if needs_fetch(old, item):
            lost = only_lost(old, item) and not self.refusals.stopped
            fetch = await self.refusals.fetch(
                self.connector, self.source, item.ref, self.env.store, self.w.meter
            )
            if lost:
                self.totals.add(CONTENT_LOST)
            if fetch is None:
                return await self._not_stored(item, old, recheck)
        if fetch is not None and fetch.status == GONE:  # like a missing item: no read, no evidence
            return Unit(ext, old, item, fetch, delete=True)
        if fetch is not None and fetch.status == DENIED:  # seen by nobody, whatever is read
            read = Read(ERROR, read_clock(self.env.clock))
        else:
            read = await read_permissions(self.connector, self.source, item.ref, self.env.clock)
        return Unit(ext, old, item, fetch, read, ingest, recheck)

    async def _not_stored(
        self, item: DiscoveredItem, old: AssetState | None, recheck: bool
    ) -> Unit | None:
        """The unit of an item whose content the store did not take; None for one that is not live:
        it is not made without content. Without ``known`` evidence there is nothing to take away."""
        if not recheck:
            self.totals.add(NOT_STORED)
        if old is None:
            return None
        current, read = self.evidence.get(old.id), None
        if current is not None and current.status == KNOWN:
            read = await read_permissions(self.connector, self.source, item.ref, self.env.clock)
        return Unit(old.external_id, old, item, read=read, recheck=recheck, not_stored=True)
