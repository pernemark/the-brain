"""What a reconcile gathers for the listed items before their write transaction, as ``Unit``\\ s.

No database connection is held while the connector is asked. The order of the items is
``brain.core.reconcile_order_calc``'s; a :class:`Reader` keeps to it and stops at a rate limit.

A connector with ``permissions_of`` is asked for the items of a part in one call, if none of them
is fetched (``docs/work/M12-72.md`` decisions 6 and 7). Which of them a retired collection holds is
asked in one statement directly before; an item by itself is read as from any connector.

**Before a unit is written** its read is made twice, unless it says ``at_one_moment``
(``docs/work/M12-104.md``), and confirmed (``docs/work/M12-100.md``,
``brain.core.reconcile_confirm``): for ``brain.core.group_size_calc``'s number of units and at the
end of each slice the source is asked whether it still gives the content the read is to count for; a
connector without ``still_gives`` is asked at once. A limit, there or at a later read, leaves a unit
with an open question as not reached: of its read only what it takes away is written.

**What a limit does to the run** is decided for the items not read once, by the item that met it:
the first one that was not read, in the order of the reads. That is the first of a part without an
answer, or, when all were answered, the next item that would have been read (one a retired
collection holds would not). If it is covered, what is not read is ``kept``; else it is
``left_out`` and the run fails after its writes. If nothing was left to be read, nothing was missed.

**A question that a limit leaves open** fails the run too, whatever else was found, since somebody
may wait to be let in (``docs/work/M12-127.md``). Its item is ``left_out``, covered or not, and
counted ``left_open``.

**An item a limit keeps from being read**, in the slice where the limit was met, gets the
collection it is listed in all the same, if that is another than in the snapshot
(``Unit.unreached``, ``docs/work/M12-113.md``). The items of later slices wait.

**A store that refuses writes** (``docs/work/M12-95.md``) ends no reads. An item whose content it
refused, or that is not fetched any more because of the refusals (``brain.core.store_refusals``),
keeps what it has. If it is live with ``known`` evidence, its permissions are read, for what they
take away. One that waits for new content is counted ``not_stored``, and the store's error is raised
after the writes; one only to be confirmed or healed (``unconfirmed``) does not fail the run. Once
an item waits, the covered ones are not read and are counted ``kept``: this job has read them, and
five attempts must not read the whole source again. A limit that was met is raised in place of the
store's error, since it says when a retry can work.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field

from brain.core.catalog import retired_reads
from brain.core.connector_api import RateLimited
from brain.core.connector_evidence_group import MAX_EVIDENCE_GROUP
from brain.core.connector_values import DiscoveredItem
from brain.core.content_confirm import Asker, resolve
from brain.core.engine_counts import LEFT_OPEN
from brain.core.group_size_calc import GroupSize
from brain.core.item_reads import (
    Read,
    read_each,
    read_group,
)
from brain.core.reconcile_calc import needs_ingest
from brain.core.reconcile_confirm import claims_of, take_answer
from brain.core.reconcile_item import ItemReading
from brain.core.reconcile_order_calc import parts
from brain.core.reconcile_unit import Unit
from brain.core.store_refusals import NOT_STORED

LEFT_OUT = "left_out"
KEPT = "kept"


@dataclass
class Reader(ItemReading):
    """The reads of one attempt. ``covered_from`` is the place of the first covered item."""

    covered_from: int
    limit: RateLimited | None = None  # once it is met, nothing is read any more
    unread: str | None = None  # how the items not read are counted: the first of them decides
    _open: list[tuple[int, Unit]] = field(default_factory=list)  # with their places
    group: GroupSize = field(default_factory=lambda: GroupSize(1))  # of the attempt (M12-116)

    @property
    def _waiting(self) -> bool:
        """Whether an item waits for content that was not stored."""
        return self.totals.get(NOT_STORED) > 0

    @property
    def failure(self) -> Exception | None:
        """What fails the run after its writes: a limit, if it left a question open, an item that is
        not covered was not read or one waits for its content; else the store's error, if one
        waits."""
        missed = self.unread == LEFT_OUT or self.totals.get(LEFT_OPEN) > 0
        if self.limit is not None and (missed or self._waiting):
            return self.limit
        return self.refusals.error if self._waiting else None

    async def read(self, items: Sequence[DiscoveredItem], start: int) -> list[Unit]:
        """The units of a slice, whose first item has the place ``start`` in the order."""
        units: list[Unit] = []
        most = MAX_EVIDENCE_GROUP if self.connector.answers_groups else 1
        at = start
        in_hand = self.limit is None  # a limit met from here on leaves items of this slice
        queue = deque(parts(items, self.before, self.covered_from - start, most))
        while queue:
            part = queue.popleft()
            if self.limit is not None or (self._waiting and at >= self.covered_from):
                await self._confirm()
                units += await self._not_reached(items[at - start :], at, in_hand)
                break
            room = self.group.room(len(self._open))
            if len(part) > room:  # the rest is read after the next question
                queue.appendleft(part[room:])
                part = part[:room]
            if len(part) == 1:
                units += await self._alone(part[0], at)
            else:
                units += await self._together(part, at)
            at += len(part)
            if not self.connector.answers_still_gives or len(self._open) >= self.group.size:
                await self._confirm()
        await self._confirm()
        return [unit for unit in units if unit.old is not None or not unit.not_stored]

    async def _confirm(self) -> None:
        """Ask for the units read since the last question, unless a limit was met."""
        asker = Asker(
            self.connector,
            self.source,
            self.env.store,
            self.env.clock,
            self.w.meter,
            self.refusals,
        )
        while self._open:
            chunk, self._open = self._open[: self.group.size], self._open[self.group.size :]
            claims = await claims_of(self.env.connect, self.w.source_id, [u for _, u in chunk])
            if self.limit is None and claims:
                self.limit = await resolve(asker, list(claims.values()))
            for place, unit in chunk:
                claim = claims.get(unit.external_id)
                if claim is None:
                    continue
                if claim.answer is None and not claim.not_stored:  # the limit
                    unit.waiting, unit.read = True, claim.read
                    self._left_open(place)
                    continue
                if claim.not_stored and not unit.recheck:
                    self.totals.add(NOT_STORED)
                take_answer(unit, claim)
            if self.limit is None:
                self.group.written()

    def _missed(self, place: int) -> None:
        """The item at ``place`` was not read: it is not written, and never counts as missing."""
        if self.unread is None:
            self.unread = KEPT if place >= self.covered_from else LEFT_OUT
        self.totals.add(self.unread)

    def _left_open(self, place: int) -> None:
        """The item at ``place`` was read, and a limit left its question open."""
        self.totals.add(LEFT_OPEN)
        if place < self.covered_from:
            self._missed(place)
        else:  # it says nothing of the covered items that are not read
            self.totals.add(LEFT_OUT)

    async def _alone(self, item: DiscoveredItem, place: int) -> list[Unit]:
        ext = item.ref.external_id
        async with self.env.connect() as conn:
            hold = await retired_reads.hold_of(
                conn, self.w.source_id, ext, item.collection_id, lock=False
            )
        if hold is not None:
            return [self._held(item)]
        try:
            unit = await self._read(item)
        except RateLimited as error:
            self.limit = error
            await self._confirm()  # the units before it: their places come first
            self._missed(place)
            return self._unreached(item)
        if unit is None:
            return []
        self._open.append((place, unit))
        return [unit]

    async def _together(self, part: Sequence[DiscoveredItem], start: int) -> list[Unit]:
        """The units of items that are not fetched. One without a read was not reached."""
        held = await self._holds(part)
        ids = [item.ref.external_id for item in part]  # what is asked for, fixed before the call
        refs = tuple(item.ref for item, hold in zip(part, held, strict=True) if not hold)
        ask = read_group if len(refs) > 1 else read_each
        reads = await ask(self.connector, self.source, refs, self.env.clock)
        if reads.limit is not None:
            self.limit = reads.limit
            await self._confirm()
        units: list[Unit] = []
        for place, (ext, item, hold) in enumerate(zip(ids, part, held, strict=True), start):
            read = reads.found.get(ext)
            if hold:
                units.append(self._held(item))
            elif read is not None:
                units.append(self._unit(ext, item, read))
                self._open.append((place, units[-1]))
            elif self.limit is not None:
                self._missed(place)
                units += self._unreached(item)
            else:  # never: an older grant would pass for a new one
                raise RuntimeError("an item of a group has neither a read nor a limit")
        return units

    def _unit(self, ext: str, item: DiscoveredItem, read: Read) -> Unit:
        old = self.before.get(ext)
        return Unit(ext, old, item, None, read, needs_ingest(old, item))

    def _unreached(self, item: DiscoveredItem) -> list[Unit]:
        """The unit of an unread item that the listing may have moved; none for any other."""
        ext = item.ref.external_id
        old = self.before.get(ext)
        if old is None or item.collection_id in (None, old.collection):
            return []
        return [Unit(ext, old, item, unreached=True)]

    async def _not_reached(
        self, items: Sequence[DiscoveredItem], start: int, in_hand: bool
    ) -> list[Unit]:
        """The held ones of ``items``, asked once for all. Of the others only the collection is
        written, and only if ``in_hand`` and a limit was met."""
        units: list[Unit] = []
        for place, (item, hold) in enumerate(
            zip(items, await self._holds(items), strict=True), start
        ):
            if hold:
                units.append(self._held(item))
            else:
                self._missed(place)
                if in_hand and self.limit is not None:
                    units += self._unreached(item)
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
