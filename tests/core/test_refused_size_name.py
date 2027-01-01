"""The name an item was read under, beside a refused size (``docs/work/M12-117.md`` criteria 1 to 4
and 7). The connector says it, the core builds it again or drops it as a whole, and nothing shows,
records or uses it. Real PostgreSQL for the engine cases; synthetic data only."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from typing import Any

import pytest

from brain.core.connector_api import (
    CheckedConnector,
    ContractViolation,
    FetchedItem,
    ItemRef,
    ItemTooLarge,
    Registry,
    SeenItem,
    Source,
)
from brain.core.engine_env import Env
from brain.operations import dry_run
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio

FIXED = "the item is larger than the source's item size limit"
CANARY = "canary-5a1e"
BIG = b"x" * 11
SAID = SeenItem(
    "big",
    f"{CANARY}/path",
    f"{CANARY}-revision",
    f"{CANARY} title",
    f"https://{CANARY}.example.invalid/{CANARY}",
)


def source(limit: int = 10) -> Source:
    made = make_source()
    return dataclasses.replace(made, limits=dataclasses.replace(made.limits, max_item_bytes=limit))


def checked(connector: FakeConnector) -> CheckedConnector:
    registry = Registry()
    registry.register("fake", lambda: connector)
    return registry.get("fake")()


def backend() -> FakeBackend:
    made = FakeBackend()
    made.add("big", "docs/big.md", BIG, principals=["public"])
    return made


class Raising(FakeConnector):
    """``fetch`` raises what ``raises`` makes."""

    raises: Callable[[], BaseException]

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        raise self.raises()


def raising(make: Callable[[], BaseException]) -> CheckedConnector:
    connector = Raising(backend())
    connector.raises = make
    return checked(connector)


async def refused(connector: CheckedConnector, ref: ItemRef | None = None) -> ItemTooLarge:
    with pytest.raises(ItemTooLarge) as info:
        await connector.fetch(source(), ref or ItemRef("big", "docs/old.md", "revision-of-before"))
    return info.value


def assert_silent(error: ContractViolation) -> None:
    """Nothing of the canary is in what the error shows of itself."""
    shown = f"{error} {error!r} {error.args}"
    assert CANARY not in shown
    assert error.__cause__ is None
    assert error.__context__ is None or CANARY not in repr(error.__context__)


def real_name(held: FakeBackend) -> SeenItem:
    item = held.items["big"]
    return SeenItem("big", item.path, item.revision, "big.md", held.link_of("big"))


# --- criterion 1: it reaches the caller ----------------------------------------------------------


async def test_what_the_connector_says_reaches_the_caller_as_the_cores_own_copy() -> None:
    held = backend()
    told: list[SeenItem] = []

    def tell(name: SeenItem, _: ItemRef) -> SeenItem:
        told.append(name)
        return name

    error = await refused(checked(FakeConnector(held, tell=tell)))
    assert str(error) == FIXED
    assert error.seen == real_name(held)
    assert error.seen is not told[0]
    object.__setattr__(told[0], "title", CANARY)  # altered after the fact: the core holds its own
    assert error.seen == real_name(held)
    assert_silent(error)


async def test_the_cores_own_refusal_names_the_item_it_built() -> None:
    held = backend()

    class Returning(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
            limits = dataclasses.replace(source.limits, max_item_bytes=1000)
            return await super().fetch(dataclasses.replace(source, limits=limits), item_ref)

    error = await refused(checked(Returning(held)))
    assert (str(error), error.seen) == (FIXED, real_name(held))


# --- criterion 2: dropped as a whole -------------------------------------------------------------


class Text(str):
    pass


class Value(SeenItem):
    pass


class Error(ItemTooLarge):
    pass


class Changing(str):
    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


def said(**changed: Any) -> Callable[[], BaseException]:
    value = dataclasses.replace(SAID, **changed)
    return lambda: ItemTooLarge(f"size {CANARY}", seen=value)


def _without_a_field() -> BaseException:
    value = dataclasses.replace(SAID)
    object.__delattr__(value, "title")
    return ItemTooLarge(CANARY, seen=value)


def _attribute_that_raises() -> BaseException:
    error = ItemTooLarge(CANARY, seen=SAID)
    del error.seen  # the core's read of it raises AttributeError
    return error


DROPPED: dict[str, Callable[[], BaseException]] = {
    "another external id": said(external_id=f"{CANARY}-other"),
    "an id that claims to equal any": said(external_id=Changing(CANARY)),
    "a subclass of str": said(title=Text(CANARY)),
    "a subclass of the value": lambda: ItemTooLarge(CANARY, seen=Value(**dataclasses.asdict(SAID))),
    "a subclass of the error": lambda: Error(CANARY, seen=SAID),
    "not a value": lambda: ItemTooLarge(CANARY, seen=(CANARY,)),  # type: ignore[arg-type]
    "a field that is not there": _without_a_field,
    "an attribute that raises": _attribute_that_raises,
    "None as a field": said(title=None),
    "a blank revision": said(source_revision=" "),
    "a path over the bound": said(path="a/" * 20_000),
    "a revision over the bound": said(source_revision=CANARY * 1000),
    "a title over the bound": said(title=CANARY * 1000),
    "a link over the bound": said(canonical_url="https://example.invalid/" + "a" * 20_000),
    "NUL in the title": said(title=f"{CANARY}\0"),
    "NUL in the revision": said(source_revision=f"{CANARY}\0"),
    "a lone surrogate": said(title=f"{CANARY}\udc80"),
    "a path with two dots": said(path=f"{CANARY}/../x"),
    "an absolute path": said(path=f"/{CANARY}"),
    "a link that is not https": said(canonical_url=f"ftp://{CANARY}.example.invalid/x"),
    "a link with a user": said(canonical_url=f"https://{CANARY}@example.invalid/x"),
}


@pytest.mark.parametrize("make", DROPPED.values(), ids=DROPPED.keys())
async def test_a_value_that_does_not_hold_is_dropped_as_a_whole(
    make: Callable[[], BaseException], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    error = await refused(raising(make))
    assert type(error) is ItemTooLarge
    assert (str(error), error.seen) == (FIXED, None)
    assert_silent(error)
    assert CANARY not in caplog.text


async def test_the_good_value_of_those_cases_is_kept(caplog: pytest.LogCaptureFixture) -> None:
    """The cases above differ from this one in the one thing named."""
    caplog.set_level(logging.DEBUG)
    error = await refused(raising(said()))
    assert error.seen == SAID
    assert_silent(error)
    assert CANARY not in repr(error.seen) + str(error.seen) + caplog.text


# --- criterion 4: outside fetch ------------------------------------------------------------------


@pytest.mark.parametrize("call", ["discover", "changes", "permissions", "still_gives"])
async def test_outside_fetch_it_is_a_plain_contract_violation(call: str) -> None:
    async def raises(*_: Any) -> Any:
        raise ItemTooLarge(CANARY, seen=SAID)

    connector = FakeConnector(backend())
    setattr(connector, call, raises)
    made = checked(connector)
    arguments: dict[str, tuple[Any, ...]] = {
        "discover": (),
        "changes": (None,),
        "permissions": (ItemRef("big"),),
        "still_gives": ((ItemRef("big", "docs/big.md", "r"),),),
    }
    if call == "still_gives":
        answer = await made.still_gives(source(), *arguments[call])  # every error: nobody
        assert not answer
        return
    with pytest.raises(ContractViolation) as info:
        await getattr(made, call)(source(), *arguments[call])
    assert type(info.value) is ContractViolation
    assert not hasattr(info.value, "seen")
    assert_silent(info.value)


# --- criteria 3 and 7: the engine records, shows and uses nothing of it ---------------------------

# Every row of every table of the platform, as text.
ROWS = (
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"
)
OBSERVED = (
    "SELECT a.external_id, a.path, a.deleted_at IS NOT NULL, r.source_revision, r.crawl_status, "
    "r.reason, e.status, e.principals::text FROM assets a "
    "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
    "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id ORDER BY 1",
    "SELECT a.external_id, r.source_revision, r.crawl_status, r.reason FROM asset_revisions r "
    "JOIN assets a ON a.id = r.asset_id ORDER BY 1, 2, 3",
    "SELECT kind, status, counts::text FROM sync_runs ORDER BY started_at, id",
)


async def grow_past_the_limit(rig: Rig) -> None:
    """One item over the limit from the start, and one that grows past it: both read again."""
    rig.add("big", BIG)
    rig.add("grows", b"small")
    await rig.sync()
    rig.backend.change("grows", BIG)
    await rig.sync()
    await rig.reconcile()


async def everything(rig: Rig) -> str:
    tables = [row[0] for row in await rig.rows(ROWS)]
    assert "sync_runs" in tables
    found = [await rig.rows(f'SELECT t::text FROM "{table}" t') for table in tables]
    return repr(found)


def connect_of(env: Env) -> Any:
    return env.connect


async def test_nothing_of_the_value_is_logged_recorded_or_reported(
    engine_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    asked: list[str] = []

    def tell(name: SeenItem, _: ItemRef) -> SeenItem:
        asked.append(name.external_id)
        return dataclasses.replace(SAID, external_id=name.external_id)

    async with make_rig(engine_url, max_item_bytes=10) as rig:
        rig.connector.tell = tell
        await grow_past_the_limit(rig)
        report = await dry_run.dry_run(connect_of(rig.env), rig.settings, rig.source_id)
        shown = repr(report.as_dict())
        stored = await everything(rig)
        assert [r[1:] for r in await rig.revisions("big")] == [("skipped", "max_item_bytes")]
        assert (await rig.current_revision("grows"))[1] == "skipped"
    assert {"big", "grows"} <= set(asked)  # the value was said, and the item stayed skipped
    assert "too-large" in shown
    for text in (caplog.text, shown, stored):
        assert CANARY not in text
    assert CANARY not in repr([record.__dict__ for record in caplog.records])


@pytest.mark.parametrize("says", [True, False])
async def test_what_sync_and_reconcile_record_does_not_depend_on_it(
    engine_url: str, says: bool
) -> None:
    """The same rows whether the connector says a value or says nothing, as before M12-117."""
    async with make_rig(engine_url, max_item_bytes=10) as rig:
        if not says:
            rig.connector.tell = lambda name, ref: None
        await grow_past_the_limit(rig)
        found = [await rig.rows(query) for query in OBSERVED]
    assets, revisions, runs = found
    assert [row[:3] + row[4:7] for row in assets] == [
        ("big", "docs/big.txt", False, "skipped", "max_item_bytes", "known"),
        ("grows", "docs/grows.txt", False, "skipped", "max_item_bytes", "known"),
    ]
    assert [row[0] for row in revisions] == ["big", "grows", "grows"]
    assert [row[:2] for row in runs] == [
        ("backfill", "succeeded"),
        ("incremental", "succeeded"),
        ("reconcile", "succeeded"),
    ]
