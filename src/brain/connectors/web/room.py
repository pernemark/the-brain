"""Whether a web source has room for a new page (``docs/work/M12-68.md``).

A site can give new addresses in every pass, and while no pass sees it whole nothing shows that the
old ones are gone. So what a source holds has a bound, ``budget_calc.KNOWN_URL_BYTES``: the charges
of its live known pages that have a revision. At the bound it takes in no new page, and it deletes
nothing for it.

``count`` reads the source's view once at the start of a pass. While what the source holds and what
a whole pass can add fit together there is no limit, and nothing more is asked: that is every
ordinary source, and one without a view. Otherwise ``look`` asks the view for the addresses that
wait in the queue, a batch at a time, before the first of them is taken from it. An address that is
not in ``_states`` is one that the source holds: there is no limit, or the view named it.

- **A page that is reported or listed with a revision** needs ``admit``. One that the source holds
  live with a revision has its place; any other takes its charge from what is left, or it is left
  out for the whole pass and counted.
- **A held page that redirects** (``moved``) makes room for its target: the charge is kept for a new
  target that waits in the queue until ``read`` says that it was read. For one that was left out
  before, it is given to nobody in this pass. Else it is free at once. The room of a page that goes
  in any other way is free in the next pass, which counts again.
- **What is left can be below zero,** since a source can be over the bound. For the target of a page
  that moved that counts as zero, so the source keeps the page and does not grow. But a run that is
  cut, or two at once, can leave both pages. So a pass that finds the source over the bound by more
  than one pass can add keeps no room for a target, and then it adds nothing at all.
- **Each call of ``changes`` asks the view anew:** another run can write between two batches. What
  this pass took in or left out stays.
- **While a new connector replays the steps of an earlier one** (``replay``) nothing is reported. So
  a page that the source does not hold by now is left out, and counts only if it does not fit. A
  page that it holds deleted and that redirects went in those steps: its charge is kept as then.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import islice

from brain.connectors.web import budget_calc
from brain.connectors.web.turns import Turns
from brain.core import connector_api

HELD = "held"  # live, with a revision: it has its place
LIVE = "live"  # live without a revision, so it has no place
DELETED = "deleted"
NEW = "new"
TAKEN = "taken"  # taken in by this pass
OUT = "out"  # left out by this pass


def _state(item: connector_api.KnownItem | None) -> str:
    if item is None:
        return NEW
    if item.deleted:
        return DELETED
    return LIVE if item.source_revision is None else HELD


class Room:
    """What one pass may still add to its source."""

    def __init__(self) -> None:
        self.left_out = 0
        self.replay = False
        self._known: connector_api.KnownItems | None = None
        self._limited = False
        self._keeps = True  # whether a page that moves keeps its room for its target
        self._left = 0
        self._states: dict[str, str] = {}
        self._kept: dict[str, int] = {}

    async def count(self, known: connector_api.KnownItems, turns: Turns) -> None:
        """What the source holds at the start of the pass. A view that cannot answer raises."""
        self.use(known)
        if not known.available:
            return
        taken = 0
        after: str | None = None
        while page := await known.live_after(after, connector_api.MAX_KNOWN_PAGE):
            for item in page:
                await turns.give()
                if item.source_revision is not None:
                    taken += budget_calc.charge_known(item.external_id)
            after = page[-1].external_id
        self._left = budget_calc.KNOWN_URL_BYTES - taken
        self._limited = self._left < budget_calc.CRAWL_URL_BYTES
        self._keeps = self._left >= -budget_calc.CRAWL_URL_BYTES

    def use(self, known: connector_api.KnownItems) -> None:
        """The view of the connector call that goes on with the pass: each call has its own, and
        what an earlier one answered may be out of date."""
        self._known = known
        own = {text: state for text, state in self._states.items() if state in (TAKEN, OUT)}
        self._states = own

    async def look(self, waiting: Iterable[str]) -> None:
        """Ask the view for the first address of ``waiting``, unless it was asked for already, and
        with it for those behind it."""
        texts: Iterator[str] = iter(waiting)
        first = next(texts, None) if self._limited else None
        if first is None or first in self._states:
            return
        behind = islice(texts, connector_api.MAX_KNOWN_LOOKUP - 1)
        wanted = [first, *(text for text in behind if text not in self._states)]
        assert self._known is not None  # there is no limit without a view
        found = await self._known.lookup(wanted)
        for text in wanted:
            self._states[text] = _state(found.get(text))

    def holds(self, text: str) -> bool:
        """Whether the page has its place already."""
        return self._states.get(text, HELD) in (HELD, TAKEN)

    def live(self, text: str) -> bool:
        """Whether the source holds the page live, with a revision or without."""
        return self.holds(text) or self._states[text] == LIVE

    def out(self, text: str) -> bool:
        """Whether this pass left the page out."""
        return self._states.get(text) == OUT

    def admit(self, text: str) -> bool:
        """Whether the page is reported or listed with a revision; a new one takes its place."""
        if self.holds(text):
            return True
        if self.out(text):
            return False
        kept = self._kept.pop(text, 0)
        cost = budget_calc.charge_known(text)
        fits = cost <= kept + max(self._left, 0)
        self._left += kept
        if fits and not self.replay:
            self._left -= cost
            self._states[text] = TAKEN
            return True
        self.left_out += not fits
        self._states[text] = OUT
        return False

    def read(self, text: str) -> None:
        """The page was read: what was kept for it and that it did not take is free."""
        self._left += self._kept.pop(text, 0)

    async def moved(self, text: str, target: str | None, *, waits: bool) -> None:
        """The page redirects to ``target``, which waits in the queue of the pass or does not."""
        if not self._limited:
            return
        charge = budget_calc.charge_known(text)
        if self.replay:
            charge = min(charge, max(self._left, 0)) if self._states[text] == DELETED else 0
            self._left -= charge
        elif not self.holds(text):
            return
        if target is not None and waits:
            await self.look((target,))
            if self._keeps and not self.holds(target):
                self._kept[target] = self._kept.get(target, 0) + charge
                return
        elif target is not None and self.out(target):
            return
        self._left += charge
