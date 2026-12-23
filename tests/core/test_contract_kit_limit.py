"""The kit rule ``rate-limited`` (``docs/work/M12-20.md`` criterion 3): the fake passes with the
pair of calls that turns a limit of the whole source on and off, and every connector that hides
the limit, or keeps it, fails with the rule. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    RateLimited,
    Source,
)
from brain.testing.connector_contract import (
    ContractFailure,
    ContractReport,
    LimitSwitch,
    Step,
    run_contract,
)
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_limit import check_limit
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-LIMIT"
GROUP = "fake:group/r"


async def run(cls: type[FakeConnector], **changes: Any) -> ContractReport:
    backend = FakeBackend()
    scenario = replace(standard_scenario(backend), **changes)
    return await run_contract(lambda: cls(backend, page_size=2), scenario)


async def fails(cls: type[FakeConnector], match: str) -> None:
    with pytest.raises(ContractFailure) as info:
        await run(cls)
    assert info.value.rule == "rate-limited", str(info.value)
    assert match in str(info.value)
    assert CANARY not in str(info.value)
    assert info.value.__context__ is None


# --- the fake passes --------------------------------------------------------------------------


async def test_the_fake_passes_with_the_pair_and_the_answers_are_counted() -> None:
    assert (await run(FakeConnector)).rate_limited == 4


async def test_a_scenario_without_the_pair_runs_as_before() -> None:
    with_pair = await run(FakeConnector)
    without = await run(FakeConnector, rate_limit=None)
    assert without == replace(with_pair, rate_limited=0)


async def test_the_pair_may_be_async_and_is_turned_off_when_the_rule_fails() -> None:
    backend = FakeBackend()
    seen: list[str] = []

    async def on() -> None:
        seen.append("on")  # and the source is not limited: every call answers

    async def off() -> None:
        seen.append("off")

    scenario = replace(standard_scenario(backend), rate_limit=LimitSwitch(on, off))
    with pytest.raises(ContractFailure, match="changes gave a result while the source was limited"):
        await run_contract(lambda: FakeConnector(backend), scenario)
    assert seen == ["on", "off"]


async def test_a_pair_needs_a_live_item_the_last_step_can_read() -> None:
    backend = FakeBackend()
    standard = standard_scenario(backend)
    only = Step(
        "one item",
        lambda: backend.add("u", "docs/u.md", b"u", principals=["fake:group/r"]),
        expect={"u": "added"},
    )
    gone = Step("gone", lambda: backend.delete("u"), expect={"u": "deleted"})
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: FakeConnector(backend), replace(standard, steps=[only, gone]))
    assert info.value.rule == "scenario"


# --- a connector that hides the limit fails ------------------------------------------------------


class AsUnknown(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        try:
            return await super().permissions(source, item_ref)
        except RateLimited:
            raise PermissionUnknown(CANARY) from None


class AsStaleEvidence(FakeConnector):
    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        try:
            return await super().permissions(source, item_ref)
        except RateLimited:
            return PermissionEvidence(["public"], self.clock())


class OwnError(ConnectorError):
    pass


class AsOwnError(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        try:
            return await super().fetch(source, item_ref)
        except RateLimited:
            raise OwnError(CANARY) from None


class AsGone(FakeConnector):
    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        try:
            return await super().fetch(source, item_ref)
        except RateLimited:
            raise ItemGone(CANARY) from None


class AsGroup(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        try:
            return await super().discover(source)
        except RateLimited as error:
            raise ExceptionGroup(CANARY, [error]) from None


class AsEmptyBatch(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        try:
            return await super().changes(source, checkpoint)
        except RateLimited:
            return ChangeBatch([], checkpoint or Checkpoint("0"), True)


class AsShorterDiscovery(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        try:
            return await super().discover(source)
        except RateLimited:
            ref = ItemRef("a", "docs/a.md")
            return Discovery([], [DiscoveredItem(ref, None, "available")], partial=True)


@pytest.mark.parametrize(
    ("cls", "match"),
    [
        (AsUnknown, "permissions raised an exception other than RateLimited"),
        (AsStaleEvidence, "permissions gave a result"),
        (AsOwnError, "fetch raised an exception other than RateLimited"),
        (AsGone, "fetch raised an exception other than RateLimited"),
        (AsGroup, "discover raised an exception other than RateLimited"),
        (AsEmptyBatch, "changes gave a result"),
        (AsShorterDiscovery, "discover gave a result"),
    ],
)
async def test_a_hidden_limit_fails(cls: type[FakeConnector], match: str) -> None:
    await fails(cls, match)


# --- a connector that keeps the limit fails ------------------------------------------------------


def keeping(method: str) -> type[FakeConnector]:
    """A connector whose ``method`` still raises the limit after it met it once."""

    class Keeping(FakeConnector):
        met: RateLimited | None = None

    async def call(self: Keeping, *args: Any) -> Any:
        if self.met is not None:
            raise self.met
        try:
            return await getattr(FakeConnector, method)(self, *args)
        except RateLimited as error:
            self.met = error
            raise

    setattr(Keeping, method, call)
    return Keeping


@pytest.mark.parametrize("method", ["changes", "discover", "fetch", "permissions"])
async def test_a_limit_kept_after_it_ended_fails(method: str) -> None:
    await fails(keeping(method), f"{method} did not answer again")


class ForgetsItems(FakeConnector):
    """Answers again after the limit, but with an empty listing."""

    met = False

    async def discover(self, source: Source) -> Discovery:
        try:
            found = await super().discover(source)
        except RateLimited:
            self.met = True
            raise
        return Discovery([], []) if self.met else found


async def test_a_shorter_listing_after_the_limit_fails() -> None:
    await fails(ForgetsItems, "discover gives other collections")


# --- the answers after the limit are those before it (M05-21 criterion 4) -------------------------


def _altered(value: Any, **changed: Any) -> Any:
    """``value`` with fields set past its own checks."""
    copy = replace(value)
    for name, given in changed.items():
        object.__setattr__(copy, name, given)
    return copy


def _entry(batch: ChangeBatch, **changed: Any) -> ChangeBatch:
    return replace(batch, changes=[_altered(batch.changes[0], **changed), *batch.changes[1:]])


def _item(found: Discovery, **changed: Any) -> Discovery:
    return replace(found, items=[_altered(found.items[0], **changed), *found.items[1:]])


def _ref(found: Any, **changed: Any) -> Any:
    return _altered(found.ref, **changed)


def _other(principals: list[str]) -> Any:
    return lambda found: PermissionEvidence(principals, found.read_at)


EVENTS = Checkpoint("0")  # from here the fake has entries to give
DIFFERENCES: dict[str, tuple[str, Any, str]] = {
    "content": ("fetch", lambda f: replace(f, content=b"other"), "content"),
    "content hash": ("fetch", lambda f: _altered(f, content_hash="0" * 64), "content_hash"),
    "title": ("fetch", lambda f: replace(f, title="other"), "title"),
    "link": (
        "fetch",
        lambda f: replace(f, canonical_url="https://example.invalid/other"),
        "canonical_url",
    ),
    "revision": ("fetch", lambda f: replace(f, source_revision="other"), "source_revision"),
    "media type": ("fetch", lambda f: replace(f, media_type="text/other"), "media_type"),
    "path": ("fetch", lambda f: replace(f, path="docs/other.md"), "path"),
    "owner": ("fetch", lambda f: replace(f, owner="other"), "owner"),
    "the ref of a fetched item": ("fetch", lambda f: replace(f, ref=ItemRef("other")), "ref"),
    "other principals": ("permissions", _other(["fake:group/other"]), "principals"),
    "fewer principals": ("permissions", _other([]), "principals"),
    "a listed revision": (
        "discover",
        lambda d: _item(d, ref=_ref(d.items[0], source_revision="other")),
        "items",
    ),
    "a listed path": (
        "discover",
        lambda d: _item(d, ref=_ref(d.items[0], path="docs/other.md")),
        "items",
    ),
    "a listed item": (
        "discover",
        lambda d: _item(d, ref=_ref(d.items[0], external_id="other")),
        "items",
    ),
    "a listed collection": ("discover", lambda d: _item(d, collection_id=None), "items"),
    "a listed status": ("discover", lambda d: _item(d, status="skipped"), "items"),
    "a listed reason": ("discover", lambda d: _item(d, reason="other"), "items"),
    "a collection": ("discover", lambda d: replace(d, collections=[], items=[]), "collections"),
    "a missing entry": ("changes", lambda b: replace(b, changes=b.changes[1:]), "entries"),
    "a key": ("changes", lambda b: _entry(b, change_key="other"), "entries"),
    "a kind": ("changes", lambda b: _entry(b, kind="renamed"), "entries"),
    "an entry's title": ("changes", lambda b: _entry(b, title="other"), "entries"),
    "an entry's revision": ("changes", lambda b: _entry(b, source_revision="other"), "entries"),
    "an entry's collection": ("changes", lambda b: _entry(b, collection_id="other"), "entries"),
    "an entry's path": ("changes", lambda b: _entry(b, path="docs/other.md"), "entries"),
    "the order": ("changes", lambda b: replace(b, changes=b.changes[::-1]), "entries"),
    "a checkpoint": (
        "changes",
        lambda b: replace(b, next_checkpoint=Checkpoint("other")),
        "checkpoint",
    ),
    "the complete flag": ("changes", lambda b: replace(b, complete=not b.complete), "complete"),
    "the partial flag": ("changes", lambda b: replace(b, partial=not b.partial), "partial"),
}


def differing(method: str, edit: Any) -> type[FakeConnector]:
    """A connector whose ``method`` gives ``edit(answer)`` once it met the limit."""

    class Differing(FakeConnector):
        met = False

    async def call(self: Differing, *args: Any) -> Any:
        try:
            found = await getattr(FakeConnector, method)(self, *args)
        except RateLimited:
            self.met = True
            raise
        return edit(found) if self.met else found

    setattr(Differing, method, call)
    return Differing


async def check(cls: type[FakeConnector]) -> int:
    """The rule alone, from a checkpoint with entries after it."""
    backend = FakeBackend()
    backend.collection("c", "Docs")
    for item in ("a", "b"):
        backend.add(item, f"docs/{item}.md", item.encode(), principals=[GROUP], collection="c")
    source = make_source()
    checks = Checks(source, frozenset({"fake"}))
    checks.keys((await FakeConnector(backend).changes(source, None)).changes)
    switch = LimitSwitch(lambda: backend.limit(60), backend.unlimit)
    return await check_limit(checks, lambda: cls(backend), switch, EVENTS)


@pytest.mark.parametrize("what", list(DIFFERENCES))
async def test_another_answer_after_the_limit_fails(what: str) -> None:
    """Mutation: drop one compared part of the rule."""
    method, edit, part = DIFFERENCES[what]
    assert await check(FakeConnector) == 4
    with pytest.raises(ContractFailure) as info:
        await check(differing(method, edit))
    assert info.value.rule == "rate-limited", str(info.value)
    assert f"{method} gives other {part}" in str(info.value)
    assert info.value.__context__ is None


class UnknownAfter(FakeConnector):
    met = False

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        try:
            found = await super().permissions(source, item_ref)
        except RateLimited:
            self.met = True
            raise
        if self.met:
            raise PermissionUnknown(CANARY)
        return found


async def test_unknown_evidence_after_the_limit_fails() -> None:
    await fails(UnknownAfter, "permissions did not answer again")


class AnotherOrder(FakeConnector):
    """The listing after the limit is in another order, and the times differ: the same answers."""

    met = False

    async def discover(self, source: Source) -> Discovery:
        try:
            found = await super().discover(source)
        except RateLimited:
            self.met = True
            raise
        return replace(found, items=found.items[::-1]) if self.met else found


async def test_the_order_of_a_listing_and_the_times_are_not_compared() -> None:
    assert (await run(AnotherOrder)).rate_limited == 4
