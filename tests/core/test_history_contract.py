"""The history of the contract (``docs/work/M12-106.md`` criteria 15 and 16): what the core refuses
of it and what the kit's rule ``history-named`` finds. Synthetic data only.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    ContractViolation,
    Discovery,
    Source,
)
from brain.testing import connector_contract
from brain.testing.connector_contract import ContractFailure, run_contract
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


async def test_the_kit_finds_a_batch_from_a_checkpoint_that_names_none() -> None:
    backend = named_backend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(
            lambda: NamesNoneAfterACheckpoint(backend, page_size=2), standard_scenario(backend)
        )
    assert info.value.rule == "history-named"
    assert "``history-named``" in (connector_contract.__doc__ or "")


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
