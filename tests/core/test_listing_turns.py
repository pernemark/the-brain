"""Checking a listing gives the event loop its turns, and lets nothing else through than before
(``docs/work/M12-69.md`` criteria 1 and 3 to 6). ``test_listing_turns_worker.py`` has the worker.

Synthetic data only. Where turns are counted or placed the clock is the test's own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from brain.core.catalog.evidence import CurrentEvidence
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import (
    ContractViolation,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    ItemRef,
)
from brain.core.connector_rebuild import discovery as rebuild
from brain.core.connector_refusals import CheckedDiscovery, RefusedItem
from brain.core.reconcile_order_calc import in_order
from brain.testing.fake_connector import make_source
from tests.core.listing_support import (
    TURN,
    Clock,
    Lister,
    ReadKey,
    addressed,
    beside,
    check,
    checked,
    clock,
    facts,
    holds,
    item,
    items,
    logged,
    named,
)

__all__ = ["clock"]  # the fixture

pytestmark = pytest.mark.anyio

CANARY = "LISTING-CANARY-4c1d"
DIRTY = f"{CANARY}\x00"
NOW = datetime(2026, 6, 1, tzinfo=UTC)
COST = 0.03  # of reading one entry: a turn is due after every second one
SHORT, LONG = 30, 2048

# --- criterion 1: how long the loop is held -------------------------------------------------------


PIECE = 0.15  # a turn is due after 0.05 (the tests with the clock hold that), then an entry ends
AFTER = 0.2  # of all the work: with many items, what is linear after the check, in one go


@pytest.mark.parametrize(
    ("count", "length"), [(3_000, LONG), (100_000, SHORT)], ids=["long", "short"]
)
async def test_a_long_listing_and_the_ordering_after_it_do_not_hold_the_loop(
    count: int, length: int
) -> None:
    """Neither limit depends on the machine: a slower one gives more pieces, not longer ones, and
    what is linear after the check is held against the whole. That is next to nothing with the
    long items, so there the last piece keeps the limit of the others. Mutations: no turn, which
    makes one piece of it all; a turn after every 1,000 entries, a third of the long listing; no
    turn in the last 15 % of the long listing."""
    listing = addressed(count, length)
    state = AssetState(
        uuid4(), "", None, uuid4(), 1, "fetched", None, "added", "", None, "indexed", uuid4()
    )
    known = {given.ref.external_id: state for given in listing.items}
    connector = checked(Lister(listing))
    async with holds() as held:
        found = (await connector.discover(make_source())).discovery
        order = in_order(found.items, known, {state.id: CurrentEvidence("known", NOW)}, NOW)
        names = {given.ref.external_id for given in order.items}
    assert len(names) == count
    *pieces, last = held
    assert len(pieces) >= 5  # or there is nothing to measure here
    assert max(pieces) <= PIECE
    assert last <= (PIECE if length == LONG else AFTER * sum(held))


# --- criterion 6: when a turn is given ------------------------------------------------------------


async def test_an_ordinary_listing_makes_no_turn(clock: Clock) -> None:
    """Mutation: a turn for every entry."""
    turns: list[None] = []
    listing = Discovery([DiscoveredCollection("c", "Docs")], [item(f"i{n}") for n in range(100)])
    async with beside(lambda: turns.append(None)):
        before = len(turns)
        found = await check(listing)
        assert len(turns) == before
    assert found == CheckedDiscovery(listing)
    assert all(a is not b for a, b in zip(found.items, listing.items, strict=True))


async def test_collections_get_turns_too(clock: Clock) -> None:
    """Mutation: turns between items only."""
    log: list[str] = []
    collections = [DiscoveredCollection(f"c{n}", "Docs") for n in range(5)]
    given = [item(f"i{n}", collection="c1") for n in range(3)]
    listing = Discovery(collections, given)
    logged({**named("c", collections), **named("i", given)}, log, clock, COST)
    async with beside(lambda: log.append(TURN)):
        log.clear()
        await check(listing)
    # c4 and i0 fall into one piece: the time goes on from the collections to the items.
    pieces = [["c0", "c1"], ["c2", "c3"], ["c4", "i0"], ["i1", "i2"]]
    assert cut(log) == pieces


def cut(log: list[str]) -> list[list[str]]:
    """The entries read between two turns."""
    pieces: list[list[str]] = [[]]
    for name in log:
        if name == TURN:
            pieces.append([])
        else:
            pieces[-1].append(name)
    return [piece for piece in pieces if piece]


async def test_two_listings_at_once_do_not_go_on_by_single_entries(clock: Clock) -> None:
    """What others do in a turn is no work of this check: the time begins when it goes on.
    Mutation: the clock read before the turn."""
    logs: list[list[str]] = [[], []]
    listings = []
    for log in logs:
        given = items(300)
        listings.append(Discovery([], given))
        logged(named("i", given), log, clock, 0.001)

    def step() -> None:
        clock.add(0.060)
        for log in logs:
            log.append(TURN)

    async with beside(step):
        found = await asyncio.gather(*(check(listing) for listing in listings))
    assert [len(one.items) for one in found] == [300, 300]
    for log in logs:
        pieces = cut(log)
        assert sum(map(len, pieces)) == 300
        assert len(pieces) >= 6
        assert all(45 <= len(piece) <= 55 for piece in pieces[:-1]), [len(p) for p in pieces]


# --- criterion 3: cancelled and closed ------------------------------------------------------------


async def test_cancelled_in_a_turn_it_ends_with_the_cancellation(clock: Clock) -> None:
    log: list[str] = []
    given = items(20)
    listing = Discovery([], given)
    logged(named("i", given), log, clock, COST)
    main: asyncio.Task[Any]

    async def stop() -> None:
        main.cancel()
        log.append("cancelled")

    main = asyncio.create_task(check(listing, stop))
    with pytest.raises(asyncio.CancelledError) as info:
        await main
    assert facts(info.value)[2] is None
    assert main.cancelled()
    for _ in range(20):  # nothing goes on without the task
        await asyncio.sleep(0)
    assert log == ["i0", "i1", "cancelled"]


def test_closed_in_a_turn_it_ends_quietly(clock: Clock) -> None:
    """Driven by hand, without a loop. Mutation: the turn inside the guard, which makes a
    violation of the ``GeneratorExit``."""
    log: list[str] = []
    given = items(20)
    listing = Discovery([], given)
    logged(named("i", given), log, clock, COST)
    work = check(listing)
    work.send(None)
    assert log == ["i0", "i1"]
    work.close()
    assert log == ["i0", "i1"]


# --- criterion 4: the rules are those of today ----------------------------------------------------

FIRST, AFTER_A_TURN, LAST = 0, 2, 7
POSITIONS = pytest.mark.parametrize(
    "at", [FIRST, AFTER_A_TURN, LAST], ids=["first", "turn", "last"]
)


class Boom(BaseException):
    """A ``BaseException`` of the connector's own."""


class RaisingKey(ReadKey):
    """Raises ``error`` at every comparison."""

    error: BaseException
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        raise self.error


def raising(make: Callable[[], BaseException]) -> Callable[[DiscoveredItem], None]:
    def alter(bad: DiscoveredItem) -> None:
        own = vars(bad.ref)  # read after the item's own fields, which write into the log
        key = RaisingKey("path")
        key.error = make()
        own[key] = own.pop("path")

    return alter


def setting(name: str, value: object) -> Callable[[DiscoveredItem], None]:
    return lambda bad: object.__setattr__(bad, name, value)


def setting_ref(name: str, value: object) -> Callable[[DiscoveredItem], None]:
    return lambda bad: object.__setattr__(bad.ref, name, value)


BROKEN: dict[str, Callable[[DiscoveredItem], None]] = {
    "a path with ..": setting_ref("path", f"docs/../{CANARY}"),
    "no path": setting_ref("path", None),
    "a blank id": setting_ref("external_id", " "),
    "the id of another item": setting_ref("external_id", "i4"),
    "an unknown status": setting("status", CANARY),
    "an unknown collection": setting("collection_id", CANARY),
    "skipped without a reason": setting("status", "skipped"),
    "a ref of another type": setting("ref", (CANARY,)),
    "a field deleted": lambda bad: object.__delattr__(bad, "reason"),
    "raises an Exception": raising(lambda: RuntimeError(CANARY)),
    "raises its own BaseException": raising(lambda: Boom(CANARY)),
    "raises GeneratorExit": raising(lambda: GeneratorExit(CANARY)),
    "raises StopIteration": raising(lambda: StopIteration(CANARY)),
    "raises StopAsyncIteration": raising(lambda: StopAsyncIteration(CANARY)),
    "raises a group": raising(lambda: BaseExceptionGroup(CANARY, [Boom(CANARY)])),
}


def eight(alter: Callable[[DiscoveredItem], None], at: int, log: list[str], clock: Clock) -> Any:
    """Eight items; the one ``at`` is altered after the constructors ran."""
    given = items(8)
    listing = Discovery([], given)
    alter(given[at])
    logged(named("i", given), log, clock, COST)
    return listing


async def outcome(listing: Discovery, log: list[str]) -> Any:
    async with beside(lambda: log.append(TURN)):
        log.clear()
        try:
            return await check(listing)
        except BaseException as error:
            return error


@POSITIONS
@pytest.mark.parametrize("alter", BROKEN.values(), ids=BROKEN.keys())
async def test_a_broken_entry_refuses_the_listing_as_without_a_turn(
    alter: Callable[[DiscoveredItem], None], at: int, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutations: a piece of work outside the guard; a value's ``StopIteration`` or
    ``GeneratorExit`` taken for the end of the check."""
    log: list[str] = []
    error = await outcome(eight(alter, at, log, clock), log)
    if at == AFTER_A_TURN:
        assert log[:4] == ["i0", "i1", TURN, "i2"]  # read directly after a turn
    assert type(error) is ContractViolation
    assert facts(error)[1:] == ("discover returned an invalid discovery", None, None)
    assert CANARY not in repr(error)

    still: list[str] = []
    monkeypatch.setattr(clock, "add", lambda seconds: None)
    without = await outcome(eight(alter, at, still, clock), still)
    assert TURN not in still
    assert facts(without) == facts(error)


@POSITIONS
@pytest.mark.parametrize(
    "alter",
    [
        setting_ref("external_id", DIRTY),
        setting_ref("path", DIRTY),
        setting("reason", DIRTY),
        setting("collection_id", DIRTY),
    ],
    ids=["id", "path", "reason", "collection"],
)
async def test_refused_text_refuses_its_entry_only(
    alter: Callable[[DiscoveredItem], None], at: int, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    log: list[str] = []
    found = await outcome(eight(alter, at, log, clock), log)
    assert log.count(TURN) == 3
    assert (len(found.items), len(found.refused_items)) == (7, 1)
    assert CANARY not in repr(found)
    monkeypatch.setattr(clock, "add", lambda seconds: None)
    still: list[str] = []
    assert await outcome(eight(alter, at, still, clock), still) == found
    assert TURN not in still


def drive(work: Coroutine[Any, Any, object], log: list[str]) -> None:
    while True:
        work.send(None)
        log.append(TURN)


@POSITIONS
@pytest.mark.parametrize("make", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_an_exit_or_a_cancellation_passes_as_the_same_object(
    make: type[BaseException], at: int, clock: Clock
) -> None:
    """As ``brain.core.guard_exceptions`` decides. Driven by hand: a loop would end."""
    error = make()
    log: list[str] = []
    work = check(eight(raising(lambda: error), at, log, clock))
    with pytest.raises(make) as info:
        drive(work, log)
    assert info.value is error
    assert log.count(TURN) == at // 2
    assert log[-1] == f"i{at}"


# --- criterion 5: altered during a turn -----------------------------------------------------------


class Altered:
    """Six items in two collections, the listing kept by the connector, and one alteration made in
    the first turn, by a task of the connector's own: ``i0`` and ``i1`` are read, the rest is not.
    """

    def __init__(self, clock: Clock, *, partial: bool = False) -> None:
        self.log: list[str] = []
        self.collections = [DiscoveredCollection("c0", "Docs"), DiscoveredCollection("c1", "Notes")]
        self.items = [item(f"i{n}", collection=f"c{n % 2}") for n in range(6)]
        self.listing = Discovery(self.collections, self.items, partial=partial)
        # Lists of the connector's own, which it can alter in place: the core takes a list too.
        object.__setattr__(self.listing, "collections", self.collections)
        object.__setattr__(self.listing, "items", self.items)
        logged(named("i", self.items), self.log, clock, COST)
        self.given = [item(f"i{n}", collection=f"c{n % 2}") for n in range(6)]  # as handed over

    async def check(self, alter: Callable[[], object]) -> CheckedDiscovery:
        async def in_the_turn() -> None:
            alter()
            self.log.append("altered")

        try:
            found = await check(self.listing, in_the_turn)
        finally:
            assert self.log[:3] == ["i0", "i1", "altered"]
        # Whatever was altered: every entry of the lists handed over is in the result once, and
        # every value in it passes the rules.
        assert self.log == ["i0", "i1", "altered", "i2", "i3", "i4", "i5"]
        ids = [given.ref.external_id for given in found.items]
        ids += [given.external_id for given in found.refused_items if given.external_id is not None]
        assert len(ids) == len(set(ids))
        assert len(found.items) + len(found.refused_items) == 6
        assert len(found.collections) + len(found.refused_collections) == 2
        again = await rebuild(found.discovery)
        assert again.discovery == found.discovery
        assert not again.refused_items
        return found


@pytest.fixture
def altered(clock: Clock) -> Altered:
    return Altered(clock)


async def refused_whole(altered: Altered, alter: Callable[[], object]) -> None:
    with pytest.raises(ContractViolation) as info:
        await altered.check(alter)
    assert facts(info.value)[1:] == ("discover returned an invalid discovery", None, None)


async def test_an_unread_item_gets_a_path_that_breaks_the_rules(altered: Altered) -> None:
    await refused_whole(altered, lambda: setting_ref("path", "docs/../x")(altered.items[4]))


async def test_an_unread_item_gets_the_id_of_a_read_one(altered: Altered) -> None:
    await refused_whole(altered, lambda: setting_ref("external_id", "i0")(altered.items[4]))


class NotAnItem(DiscoveredItem):
    pass


async def test_an_unread_item_gets_another_class(altered: Altered) -> None:
    """The class was right when the lists were taken; it is asked again when the item is read."""
    await refused_whole(altered, lambda: setting("__class__", NotAnItem)(altered.items[4]))


async def test_an_unread_item_gets_refused_text(altered: Altered) -> None:
    found = await altered.check(lambda: setting_ref("external_id", DIRTY)(altered.items[4]))
    assert list(found.items) == [*altered.given[:4], altered.given[5]]
    assert found.refused_items == (RefusedItem(None, "docs/i4.md", "r1", "c0", ("external_id",)),)


async def test_an_unread_item_gets_another_valid_path(altered: Altered) -> None:
    found = await altered.check(lambda: setting_ref("path", "docs/new.md")(altered.items[4]))
    altered.given[4] = item("i4", "docs/new.md", "c0")
    assert list(found.items) == altered.given


@pytest.mark.parametrize("value", ["docs/../x", DIRTY, "docs/new.md", None])
async def test_a_read_item_is_not_looked_at_again(altered: Altered, value: object) -> None:
    def alter() -> None:
        bad = altered.items[1]
        setting_ref("path", value)(bad)
        setting_ref("external_id", value)(bad)
        setting("ref", ItemRef("other", "docs/other.md"))(bad)
        setting("collection_id", value)(bad)
        setting("status", value)(bad)

    assert list((await altered.check(alter)).items) == altered.given


LISTS: dict[str, Callable[[Altered], object]] = {
    "the list grows": lambda a: a.items.append(item("i6")),
    "the list grows at its head": lambda a: a.items.insert(0, item("i6")),
    "the list loses an unread item": lambda a: a.items.pop(),
    "the list loses a read item": lambda a: a.items.pop(0),
    "the list is emptied": lambda a: a.items.clear(),
    "another object in the list": lambda a: a.items.__setitem__(5, item("i6")),
    "another list": lambda a: setting("items", [item("i6")])(a.listing),  # type: ignore[arg-type]
    "the collections are emptied": lambda a: a.collections.clear(),
    "other collections": lambda a: setting("collections", ())(a.listing),  # type: ignore[arg-type]
}


@pytest.mark.parametrize("alter", LISTS.values(), ids=LISTS.keys())
async def test_the_lists_are_those_handed_over(
    altered: Altered, alter: Callable[[Altered], object]
) -> None:
    """Mutation: the list read again after a turn."""
    found = await altered.check(lambda: alter(altered))
    assert list(found.items) == altered.given
    assert [c.external_id for c in found.collections] == ["c0", "c1"]


async def test_a_read_collection_gets_another_id(altered: Altered) -> None:
    """Items are checked against the collections as they were built again."""
    found = await altered.check(
        lambda: object.__setattr__(altered.collections[0], "external_id", "c9")
    )
    assert [c.external_id for c in found.collections] == ["c0", "c1"]
    assert list(found.items) == altered.given


async def test_an_unread_item_names_the_new_id_of_a_read_collection(altered: Altered) -> None:
    def alter() -> None:
        object.__setattr__(altered.collections[0], "external_id", "c9")
        setting("collection_id", "c9")(altered.items[4])

    await refused_whole(altered, alter)


@pytest.mark.parametrize("named_after", ["c0", "c9"])
async def test_altered_in_a_turn_between_two_collections(clock: Clock, named_after: str) -> None:
    """``c0`` and ``c1`` are read when ``c0`` gets another id and the list of items another item.
    Mutation: the items checked against the ids of the collections handed over."""
    log: list[str] = []
    collections = [DiscoveredCollection(f"c{n}", "Docs") for n in range(4)]
    given = [item("i0", collection="c0"), item("i1", collection="c3")]
    listing = Discovery(collections, given)
    object.__setattr__(listing, "items", given)
    logged(named("c", collections), log, clock, COST)

    async def alter() -> None:
        object.__setattr__(collections[0], "external_id", "c9")
        setting("collection_id", named_after)(given[0])
        given.append(item("i2"))
        log.append("altered")

    if named_after == "c9":  # an id that no collection had when it was read
        with pytest.raises(ContractViolation):
            await check(listing, alter)
    else:
        found = await check(listing, alter)
        assert [c.external_id for c in found.collections] == ["c0", "c1", "c2", "c3"]
        assert list(found.items) == [item("i0", collection="c0"), item("i1", collection="c3")]
    assert log[:3] == ["c0", "c1", "altered"]


@pytest.mark.parametrize("partial", [True, False])
async def test_partial_is_that_of_the_listing_handed_over(partial: bool, clock: Clock) -> None:
    """Mutation: ``partial`` read at the end."""
    altered = Altered(clock, partial=partial)
    found = await altered.check(lambda: object.__setattr__(altered.listing, "partial", not partial))
    assert found.partial is partial


@pytest.mark.parametrize("alter", ["deleted", "no bool"])
async def test_partial_altered_to_no_flag_changes_nothing(altered: Altered, alter: str) -> None:
    def change() -> None:
        if alter == "deleted":
            object.__delattr__(altered.listing, "partial")
        else:
            object.__setattr__(altered.listing, "partial", CANARY)

    assert (await altered.check(change)).partial is False
