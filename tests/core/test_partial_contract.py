"""``partial`` on ``Discovery`` and ``ChangeBatch``: the values, the rebuild in
``CheckedConnector`` and the contract kit (M10-10 criteria 1 to 3). Synthetic data only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.core import connector_rebuild
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ContractViolation,
    DiscoveredItem,
    Discovery,
    ItemRef,
    Source,
)
from brain.core.connector_errors import InvalidValue
from brain.testing.fake_connector import FakeConnector
from tests.core.test_connector_contract import fails, run

pytestmark = pytest.mark.anyio

DIRTY = "bad\x00title"


def a_batch(**kwargs: Any) -> ChangeBatch:
    return ChangeBatch([Change("deleted", "a", "k")], Checkpoint("1"), True, **kwargs)


def a_discovery(**kwargs: Any) -> Discovery:
    return Discovery([], [DiscoveredItem(ItemRef("a", "docs/a.txt"), None, "available")], **kwargs)


def refusing_batch(**kwargs: Any) -> ChangeBatch:
    changes = [Change("deleted", "a", "k"), Change("deleted", DIRTY, "k2")]
    return ChangeBatch(changes, Checkpoint("1"), True, **kwargs)


def refusing_discovery(**kwargs: Any) -> Discovery:
    items = [DiscoveredItem(ItemRef(ext, "docs/a.txt"), None, "available") for ext in ("a", DIRTY)]
    return Discovery([], items, **kwargs)


# --- criterion 1: the values ---------------------------------------------------------------------


def test_the_default_is_false_and_true_builds() -> None:
    assert a_batch().partial is False
    assert a_discovery().partial is False
    assert a_batch(partial=True).partial is True
    assert a_discovery(partial=True).partial is True


@pytest.mark.parametrize("value", [1, 0, "yes", None])
@pytest.mark.parametrize("build", [a_batch, a_discovery])
def test_partial_is_exactly_a_bool(build: Any, value: object) -> None:
    with pytest.raises(InvalidValue, match=r"^partial must be a bool$"):
        build(partial=value)


# --- criterion 2: the rebuild --------------------------------------------------------------------


@pytest.mark.parametrize("partial", [True, False])
async def test_the_checked_results_keep_the_flag(partial: bool) -> None:
    batch = connector_rebuild.change_batch(a_batch(partial=partial))
    discovery = await connector_rebuild.discovery(a_discovery(partial=partial))
    assert (batch.partial, batch.batch.partial) == (partial, partial)
    assert (discovery.partial, discovery.discovery.partial) == (partial, partial)


@pytest.mark.parametrize("partial", [True, False])
async def test_the_flag_survives_refused_entries(partial: bool) -> None:
    batch = connector_rebuild.change_batch(refusing_batch(partial=partial))
    discovery = await connector_rebuild.discovery(refusing_discovery(partial=partial))
    assert batch.refused
    assert discovery.refused_items
    assert batch.partial is partial
    assert discovery.partial is partial


@pytest.mark.parametrize("value", [1, "yes", None])
async def test_a_flag_altered_after_construction_is_a_violation(value: object) -> None:
    batch, discovery = a_batch(), a_discovery()
    object.__setattr__(batch, "partial", value)
    object.__setattr__(discovery, "partial", value)
    with pytest.raises(ContractViolation):
        connector_rebuild.change_batch(batch)
    with pytest.raises(ContractViolation):
        await connector_rebuild.discovery(discovery)


async def test_a_deleted_flag_is_refused_not_read_from_the_class_default() -> None:
    batch, discovery = a_batch(partial=True), a_discovery(partial=True)
    object.__delattr__(batch, "partial")
    object.__delattr__(discovery, "partial")
    with pytest.raises(ContractViolation):
        connector_rebuild.change_batch(batch)
    with pytest.raises(ContractViolation):
        await connector_rebuild.discovery(discovery)


# --- criterion 3: the kit ------------------------------------------------------------------------


class BadBatchFlag(FakeConnector):
    value: object = 1

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        object.__setattr__(batch, "partial", self.value)
        return batch


class BadDiscoveryFlag(FakeConnector):
    async def discover(self, source: Source) -> Discovery:
        found = await super().discover(source)
        object.__setattr__(found, "partial", 1)
        return found


class MissingBatchFlag(FakeConnector):
    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        batch = await super().changes(source, checkpoint)
        object.__delattr__(batch, "partial")
        return batch


@pytest.mark.parametrize("cls", [BadBatchFlag, BadDiscoveryFlag, MissingBatchFlag])
async def test_the_kit_refuses_a_flag_that_is_not_a_bool(cls: type[FakeConnector]) -> None:
    await fails("value-type", cls, match="partial")


async def test_the_kit_accepts_a_partial_connector() -> None:
    report = await run(partial=True)
    assert report.changes > 0
    assert report.discovered > 0
