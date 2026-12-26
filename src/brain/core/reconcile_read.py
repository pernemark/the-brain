"""What a reconcile gathers for the listed items before their write transaction, as ``Unit``\\ s.

No database connection is held while the connector is asked. The order of the items is
``brain.core.reconcile_order_calc``'s; a :class:`Reader` keeps to it and stops at a rate limit.

A connector with ``permissions_of`` is asked for the items of a part in one call, if none of them
is fetched (``docs/work/M12-72.md`` decisions 6 and 7). Which of them a retired collection holds is
asked in one statement directly before it; an item by itself is read as from every connector.

**What a limit does to the run** is decided once, by the item that met it: the first one that was
not read, in the order of the reads. That is the first of a part without an answer, or, when all
were answered, the next item that would have been read (one a retired collection holds would not).
If it is covered, what is not read is ``kept`` and the run succeeds; else it is ``left_out`` and the
run fails after its writes. If nothing was left to be read, nothing was missed.

**A store that refuses writes** (``docs/work/M12-93.md``, amendment 2) ends the attempt, except for
an item that is fetched for nothing but its lost content: that one is kept, as one whose fetch
confirms nothing, and its permissions are read. After the first refusal no item is fetched for lost
content alone, since a store that hangs would hold up what the reads of the permissions take away.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from brain.core.catalog import retired_reads
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import RateLimited, Source
from brain.core.connector_evidence_group import MAX_EVIDENCE_GROUP
from brain.core.connector_refusals import RefusedItem
from brain.core.connector_values import DiscoveredItem
from brain.core.content_store import ContentStoreError
from brain.core.engine_counts import Counts
from brain.core.engine_env import Env
from brain.core.item_reads import (
    ERROR,
    GONE,
    Fetch,
    Read,
    fetch_item,
    read_each,
    read_group,
    read_permissions,
)
from brain.core.job_types import read_clock
from brain.core.known_binding import BoundConnector
from brain.core.reconcile_calc import needs_fetch, needs_ingest, only_lost, unconfirmed
from brain.core.reconcile_order_calc import parts
from brain.core.reconcile_unit import Unit, Writer

LEFT_OUT = "left_out"
KEPT = "kept"
CONTENT_LOST = "content_lost"  # fetched only because its stored content is lost


@dataclass
class Reader:
    """The reads of one attempt. ``covered_from`` is the place of the first covered item."""

    env: Env
    w: Writer
    totals: Counts
    connector: BoundConnector
    source: Source
    before: Mapping[str, AssetState]
    covered_from: int
    limit: RateLimited | None = None  # once it is met, nothing is read any more
    unread: str | None = None  # how the items not read are counted: the first of them decides
    refusal: str | None = None  # the class of the store's error: no more fetches for lost content
    not_healed: int = 0  # the lost items kept for it

    @property
    def failure(self) -> RateLimited | None:
        """The limit if it fails the run: an item that is not covered was not read."""
        return self.limit if self.unread == LEFT_OUT else None

    async def read(self, items: Sequence[DiscoveredItem], start: int) -> list[Unit]:
        """The units of a slice, whose first item has the place ``start`` in the order."""
        units: list[Unit] = []
        most = MAX_EVIDENCE_GROUP if self.connector.answers_groups else 1
        at = start
        for part in parts(items, self.before, self.covered_from - start, most):
            if self.limit is not None:
                units += await self._not_reached(items[at - start :], at)
                break
            if len(part) == 1:
                units += await self._alone(part[0], at)
            else:
                units += await self._together(part, at)
            at += len(part)
        return units

    def _missed(self, place: int) -> None:
        """The item at ``place`` was not read: it is not written, and never counts as missing."""
        if self.unread is None:
            self.unread = KEPT if place >= self.covered_from else LEFT_OUT
        self.totals.add(self.unread)

    async def _alone(self, item: DiscoveredItem, place: int) -> list[Unit]:
        ext = item.ref.external_id
        async with self.env.connect() as conn:
            hold = await retired_reads.hold_of(
                conn, self.w.source_id, ext, item.collection_id, lock=False
            )
        if hold is not None:
            return [self._held(item)]
        try:
            return [await self._read(item)]
        except RateLimited as error:
            self.limit = error
        self._missed(place)
        return []

    async def _read(self, item: DiscoveredItem) -> Unit:
        ext = item.ref.external_id
        old = self.before.get(ext)
        ingest, recheck = needs_ingest(old, item), unconfirmed(old, item)
        fetch = None
        if only_lost(old, item):
            fetch = await self._fetch_lost(item)
        elif needs_fetch(old, item):
            fetch = await self._fetch(item)
        if fetch is not None and fetch.status == GONE:  # like a missing item: no read, no evidence
            return Unit(ext, old, item, fetch, delete=True)
        read = await read_permissions(self.connector, self.source, item.ref, self.env.clock)
        return Unit(ext, old, item, fetch, read, ingest, recheck)

    async def _fetch(self, item: DiscoveredItem) -> Fetch:
        return await fetch_item(self.connector, self.source, item.ref, self.env.store, self.w.meter)

    async def _fetch_lost(self, item: DiscoveredItem) -> Fetch | None:
        """The fetch of an item for its lost content alone; None once the store refused one."""
        fetch = None
        if self.refusal is None:
            try:
                fetch = await self._fetch(item)
            except ContentStoreError as error:
                self.refusal = type(error).__name__
            self.totals.add(CONTENT_LOST)
        if fetch is None:
            self.not_healed += 1
        return fetch

    async def _together(self, part: Sequence[DiscoveredItem], start: int) -> list[Unit]:
        """The units of items that are not fetched. One without a read was not reached."""
        held = await self._holds(part)
        ids = [item.ref.external_id for item in part]  # what is asked for, fixed before the call
        refs = tuple(item.ref for item, hold in zip(part, held, strict=True) if not hold)
        ask = read_group if len(refs) > 1 else read_each
        reads = await ask(self.connector, self.source, refs, self.env.clock)
        self.limit = reads.limit
        units: list[Unit] = []
        for place, (ext, item, hold) in enumerate(zip(ids, part, held, strict=True), start):
            read = reads.found.get(ext)
            if hold:
                units.append(self._held(item))
            elif read is not None:
                units.append(self._unit(ext, item, read))
            elif self.limit is not None:
                self._missed(place)
            else:  # never: an older grant would pass for a new one
                raise RuntimeError("an item of a group has neither a read nor a limit")
        return units

    def _unit(self, ext: str, item: DiscoveredItem, read: Read) -> Unit:
        old = self.before.get(ext)
        return Unit(ext, old, item, None, read, needs_ingest(old, item))

    async def _not_reached(self, items: Sequence[DiscoveredItem], start: int) -> list[Unit]:
        """The held ones of ``items``, asked once for all; the others are not written."""
        units: list[Unit] = []
        for place, (item, hold) in enumerate(
            zip(items, await self._holds(items), strict=True), start
        ):
            if hold:
                units.append(self._held(item))
            else:
                self._missed(place)
        return units

    async def _holds(self, items: Sequence[DiscoveredItem]) -> list[bool]:
        """Whether a retired collection holds or hides each of ``items``, which is then not read."""
        named = [(item.ref.external_id, item.collection_id) for item in items]
        async with self.env.connect() as conn:
            holds = await retired_reads.holds_of(conn, self.w.source_id, named)
        return [hold is not None for hold in holds]

    def _held(self, item: DiscoveredItem) -> Unit:
        ext = item.ref.external_id
        return Unit(ext, self.before.get(ext), item, held=True)


def refused_unit(env: Env, before: Mapping[str, AssetState], entry: RefusedItem) -> Unit:
    """A listed item the guard refused: listed (never a missing-item deletion), neither fetched nor
    read; its read is ``error``, so an older grant never stays current."""
    assert entry.external_id is not None
    ext = entry.external_id
    return Unit(ext, before.get(ext), read=Read(ERROR, read_clock(env.clock)), refused=entry)
