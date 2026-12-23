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
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-LIMIT"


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
    await fails(ForgetsItems, "discover lists other items")
