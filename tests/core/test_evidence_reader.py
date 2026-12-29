"""The engine's own guards around a call for several items, below the copies that
``CheckedConnector`` hands out (``docs/work/M12-72.md`` decisions 3 and 5, criteria 3 and 6).

The reader is asked directly, with calls written for the test, so each guard is seen by itself. No
database; synthetic data only. The mutation a test turns red on is in its docstring.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from brain.core.connector_api import (
    ConnectorError,
    DiscoveredItem,
    ItemRef,
    PermissionEvidence,
    Source,
)
from brain.core.connector_evidence_check import CheckedAnswer, CheckedEvidence
from brain.core.engine_counts import Counts
from brain.core.item_reads import read_each
from brain.core.reconcile_read import Reader
from brain.testing.fake_connector import make_source
from tests.core.group_support import group_of, read_at, refs

pytestmark = pytest.mark.anyio


class Calls:
    """The bound calls, which rename each ref they were given: ``i0`` to ``i2`` and back."""

    answers_groups = True
    answers_still_gives = True

    def __init__(self, given: Mapping[str, CheckedAnswer] | None) -> None:
        self.given = given  # what the call for several gives; None: it fails

    @staticmethod
    def _rename(ref: ItemRef) -> None:
        object.__setattr__(ref, "external_id", f"i{2 - int(ref.external_id[1:])}")

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        number = int(item_ref.external_id[1:])
        self._rename(item_ref)
        return PermissionEvidence([group_of(number)], read_at(number))

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> CheckedEvidence:
        if self.given is None:
            raise ConnectorError("no answer")
        for ref in refs:
            self._rename(ref)
        return CheckedEvidence(self.given, None)


class NothingHeld(Reader):
    async def _confirm(self) -> None:  # the question needs the database; not this test's subject
        self._open.clear()

    async def _holds(self, items: Any) -> list[bool]:
        return [False] * len(items)


def now() -> datetime:
    return datetime.now(UTC)


def reader(calls: Calls) -> Reader:
    env: Any = SimpleNamespace(clock=now)
    unused: Any = None
    connector: Any = calls
    return NothingHeld(env, unused, Counts(), connector, make_source(), {}, {}, covered_from=3)


def listed() -> list[DiscoveredItem]:
    """Three items; without a stored asset they are skipped ones, so none is fetched."""
    return [
        DiscoveredItem(ItemRef(ref.external_id, f"{ref.external_id}.md"), None, "skipped", "large")
        for ref in refs(3)
    ]


OWN = {f"i{n}": (group_of(n),) for n in range(3)}


async def test_the_single_calls_answer_for_the_id_they_were_given() -> None:
    """Mutation: the id read after the call."""
    calls: Any = Calls(None)
    found = await read_each(calls, make_source(), refs(3), now)
    assert {ext: read.principals for ext, read in found.found.items()} == OWN


@pytest.mark.parametrize("fails", [False, True])
async def test_a_unit_is_that_of_the_id_that_was_asked_for(fails: bool) -> None:
    """Mutation: the ids of a group read after the call."""
    given = {f"i{n}": CheckedAnswer("known", (group_of(n),), read_at(n)) for n in range(3)}
    units = await reader(Calls(None if fails else given)).read(listed(), 0)
    found = {unit.external_id: unit.read.principals for unit in units if unit.read is not None}
    assert [unit.external_id for unit in units] == ["i0", "i1", "i2"]
    assert found == OWN


async def test_an_item_with_neither_a_read_nor_a_limit_ends_the_run() -> None:
    """Else its older grant would stand in a run that succeeds. Mutation: the item passed over."""
    given = {f"i{n}": CheckedAnswer("unknown") for n in (0, 2)}
    with pytest.raises(RuntimeError, match="neither a read nor a limit"):
        await reader(Calls(given)).read(listed(), 0)
