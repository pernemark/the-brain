"""The history of the contract (``docs/work/M12-106.md`` criteria 15 and 16): what the core refuses
of it and what the kit's rule ``history-named`` finds. Synthetic data only.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from brain.api.citation_policy import cite
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ContractViolation,
    Discovery,
    Source,
)
from brain.testing import connector_contract
from brain.testing.connector_contract import ContractFailure, run_contract
from brain.testing.connector_contract_links import HistoryRule, names_commit
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.fake_scenario import standard_scenario
from tests.core.engine_support import HookedConnector, Rig, make_rig
from tests.core.history_support import hold, name, stored

pytestmark = pytest.mark.anyio

SECRET = "value-that-is-not-logged"
TOO_LONG = SECRET + "x" * 2048


class Tampered(HookedConnector):
    """The histories of a batch, or of a listed collection, are set after the value was built."""

    histories: Any = None
    listed: Any = None

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        if self.histories is not None:
            object.__setattr__(batch, "histories", self.histories)
        return batch

    async def discover(self, source: Source) -> Discovery:
        listing: Discovery = await super().discover(source)
        if self.listed is not None:
            for collection in listing.collections:
                object.__setattr__(collection, "history", self.listed)
        return listing


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Tampered) as made:
        hold(made, "a", "h1", "c1")
        await made.sync()
        yield made


def tampered(rig: Rig) -> Tampered:
    assert isinstance(rig.connector, Tampered)
    return rig.connector


@pytest.mark.parametrize(
    "bad",
    [
        (("A", 5),),
        (("A", b"h"),),
        (("A", " "),),
        (("A", TOO_LONG),),
        (("A", SECRET + "\x00"),),
        (("A", SECRET), ("A", "other")),
        (("A" + TOO_LONG, SECRET),),
        (("A", SECRET, SECRET),),
        "A",
    ],
)
async def test_bad_histories_of_a_batch_refuse_the_batch(
    rig: Rig, bad: Any, caplog: pytest.LogCaptureFixture
) -> None:
    tampered(rig).histories = bad
    name(rig, "h2")
    with caplog.at_level(logging.DEBUG), pytest.raises(ContractViolation) as info:
        await rig.sync()
    assert await stored(rig) == ("h1", "h1")
    assert SECRET not in caplog.text
    assert SECRET not in str(info.value)


@pytest.mark.parametrize("bad", [5, b"h", " ", TOO_LONG, SECRET + "\x00"])
async def test_a_bad_history_in_a_listing_is_the_collections_own_fault(
    rig: Rig, bad: Any, caplog: pytest.LogCaptureFixture
) -> None:
    tampered(rig).listed = bad
    # A blank name fails the listing, any other bad one refuses its collection.
    with caplog.at_level(logging.DEBUG), contextlib.suppress(ContractViolation):
        await rig.reconcile()
    assert await stored(rig) == ("h1", "h1")
    assert SECRET not in caplog.text


def test_the_repr_of_the_values_does_not_show_a_history() -> None:
    batch = ChangeBatch([], Checkpoint("1"), True, histories=[("A", SECRET)])
    assert SECRET not in repr(batch)


# --- the kit --------------------------------------------------------------------------------------


class NamesNoneAfterACheckpoint(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        return batch if checkpoint is None else dataclasses.replace(batch, histories=())


def named_backend() -> FakeBackend:
    backend = FakeBackend()
    backend.histories.update({"c1": "h", "c2": "h"})
    return backend


async def test_the_fake_that_names_histories_passes() -> None:
    backend = named_backend()
    await run_contract(lambda: FakeConnector(backend, page_size=2), standard_scenario(backend))


BLOB = "https://github.com/octo/docs/blob/" + "a" * 40 + "/x.md"
COMMIT = "https://github.com/octo/docs/commit/" + "a" * 40


def linked(links: dict[str, str]) -> FakeBackend:
    backend = named_backend()
    backend.links.update(links)
    return backend


async def names_none(backend: FakeBackend) -> None:
    await run_contract(
        lambda: NamesNoneAfterACheckpoint(backend, page_size=2), standard_scenario(backend)
    )


@pytest.mark.parametrize(
    "links",
    [
        dict.fromkeys(("a", "b", "d"), BLOB),
        dict.fromkeys(("a", "b", "d"), COMMIT),
        {"d": BLOB},  # one item of several, in a batch from a checkpoint
    ],
    ids=["files", "commits", "one"],
)
async def test_the_kit_finds_a_batch_from_a_checkpoint_that_names_none(
    links: dict[str, str],
) -> None:
    with pytest.raises(ContractFailure) as info:
        await names_none(linked(links))
    assert info.value.rule == "history-named"
    assert "``history-named``" in (connector_contract.__doc__ or "")


async def test_a_batch_without_a_name_passes_where_no_link_names_a_commit() -> None:
    await names_none(named_backend())


def entry(external_id: str) -> Change:
    return Change("added", external_id, f"key-{external_id}", f"{external_id}.md", "1", "t", "c1")


def test_a_step_is_not_judged_by_the_notes_of_the_one_before() -> None:
    rule = HistoryRule()
    rule.step()
    rule.batch([entry("a")], [("c1", "h")])
    rule.batch([entry("a"), entry("b")], [])
    with pytest.raises(ContractFailure):
        rule.fetched("b", BLOB)
    rule.step()
    rule.batch([entry("c")], [("c1", "h")])
    rule.fetched("a", BLOB)
    rule.fetched("b", BLOB)
    rule.fetched("c", BLOB)


OLD = "f" * 40  # the commit of the other link, which no link of the table has
REPOSITORY = "https://github.com/octo/docs"


@pytest.mark.parametrize(
    "link",
    [
        BLOB,
        COMMIT,
        f"{REPOSITORY}/blob/{'b' * 64}/dir/x.md",
        f"{REPOSITORY}/commit/{'b' * 64}",
        f"{REPOSITORY}/blob/main/x.md",
        f"{REPOSITORY}/blob/abc1234/x.md",
        f"{REPOSITORY}/blob/{'a' * 39}/x.md",
        f"{REPOSITORY}/blob/{'a' * 41}/x.md",
        f"{REPOSITORY}/commit/{'A' * 40}",
        f"{REPOSITORY}/blob/{'a' * 40}",
        f"{BLOB}?plain=1",
        f"{BLOB}#L1",
        f"{COMMIT}/x",
        f"{REPOSITORY}/issues/1",
        REPOSITORY,
    ],
)
def test_the_kit_and_the_citation_agree_on_which_link_names_a_commit(link: str) -> None:
    def takes(asset: str) -> bool:
        found = cite(
            revision_link=link,
            asset_link=asset,
            source_revision="1",
            revision_id=uuid4(),
            captured_at=datetime(2026, 1, 1, tzinfo=UTC),
            anchor=None,
            current=False,
        )
        assert found is not None
        return found.link != asset

    taken = takes(f"{REPOSITORY}/blob/{OLD}/x.md") or takes(f"{REPOSITORY}/commit/{OLD}")
    assert names_commit(link) is taken


@pytest.mark.parametrize(
    "bad", [(("c1", 5),), (("c1", " "),), (("c1", TOO_LONG),), (("c1", "h"), ("c1", "i"))]
)
async def test_the_kit_refuses_bad_histories(bad: Any) -> None:
    class Bad(FakeConnector):
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            batch = await super().changes(source, checkpoint)
            object.__setattr__(batch, "histories", bad)
            return batch

    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: Bad(backend, page_size=2), standard_scenario(backend))
    assert SECRET not in str(info.value)
