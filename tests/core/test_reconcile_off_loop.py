"""What a reconcile does with a whole listing runs off the event loop
(``docs/work/M12-70.md`` criterion 7, amendments): the ordering, the set of the listed names and
the list of what is missing. Also the one line of ``item_reads`` of the amendment after M12-72.

Real PostgreSQL through the real handlers, the fake connector and store. The tests look at the
thread a function runs in and hold it there with events; nothing depends on the machine's speed.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core import reconcile
from brain.core.connector_api import ItemRef, PermissionUnknown
from brain.core.connector_refusals import RefusedItem
from brain.core.item_reads import read_group
from brain.core.reconcile_order_calc import listed_names, unlisted
from brain.testing.fake_connector import make_source
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio

OFF_LOOP = ["in_order", "listed_names", "unlisted"]
ITEMS = ["z-gone", "k-kept", "a-gone", "m-gone"]
WAIT = 30.0
NOW = datetime(2026, 6, 1, tzinfo=UTC)


async def filled(rig: Rig) -> None:
    """Four items a sync wrote, three of them then gone from the source."""
    for name in ITEMS:
        rig.add(name)
    await rig.sync()
    for name in ITEMS:
        if name.endswith("-gone"):
            rig.backend.delete(name)


async def written(rig: Rig) -> list[list[tuple[Any, ...]]]:
    """All that a reconcile writes of items."""
    return [
        await rig.rows(query)
        for query in (
            "SELECT external_id, deleted_at, current_revision_id, current_evidence_id "
            "FROM assets ORDER BY external_id",
            "SELECT asset_id, kind, change_key FROM asset_changes ORDER BY seq",
            "SELECT id FROM permission_evidence ORDER BY id",
            "SELECT asset_id, state FROM coverage_items ORDER BY asset_id",
        )
    ]


def wrapped(monkeypatch: pytest.MonkeyPatch, name: str, before: Callable[[], None]) -> None:
    """``before`` runs in the caller's thread before the reconcile's function ``name``."""
    original = getattr(reconcile, name)

    def run(*args: Any) -> Any:
        before()
        return original(*args)

    monkeypatch.setattr(reconcile, name, run)


def noting(into: list[int]) -> Callable[[], None]:
    return lambda: into.append(threading.get_ident())


async def test_the_work_on_a_whole_listing_runs_off_the_loop(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: any of the three called without a thread."""
    await filled(rig)
    ran: dict[str, list[int]] = {name: [] for name in OFF_LOOP}
    for name in OFF_LOOP:
        wrapped(monkeypatch, name, noting(ran[name]))
    await rig.reconcile()
    loop = threading.get_ident()
    for name in OFF_LOOP:
        assert len(ran[name]) == 1, name
        assert ran[name][0] != loop, name
    deleted = await rig.rows(
        "SELECT a.external_id FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE c.kind = 'deleted' ORDER BY c.seq"
    )
    assert [row[0] for row in deleted] == ["a-gone", "m-gone", "z-gone"]


@pytest.mark.parametrize("name", OFF_LOOP)
async def test_a_cancellation_during_the_work_on_a_listing_writes_nothing_more(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Held in its thread, the function is where the run is cancelled; the cancellation does not
    wait for it. Mutation: the function called without a thread."""
    await filled(rig)
    entered, release = threading.Event(), threading.Event()
    threads: list[int] = []

    def hold() -> None:
        threads.append(threading.get_ident())
        entered.set()
        release.wait(WAIT)

    wrapped(monkeypatch, name, hold)
    untouched = await written(rig)
    task = asyncio.create_task(rig.reconcile())
    try:
        assert await asyncio.to_thread(entered.wait, WAIT)
        assert threads != [threading.get_ident()]
        held = await written(rig)
        if name == "in_order":
            assert held == untouched  # before the first item is read
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=WAIT)
        assert done
        assert task.cancelled()
        assert not release.is_set()
    finally:
        release.set()
    assert await written(rig) == held
    assert not [row for row in held[1] if row[1] == "deleted"]


def test_the_listed_names_and_what_is_missing() -> None:
    """As before M12-70: a refused item counts as listed if it has an id; what is missing is
    sorted."""

    class Listed:
        def __init__(self, name: str) -> None:
            self.ref = ItemRef(name, f"docs/{name}.md")

    refused = [RefusedItem(name, None, None, None, ("path",)) for name in ("r", None)]
    names = listed_names([Listed("b")], refused)  # type: ignore[list-item]
    assert names == {"b", "r"}
    assert unlisted({"z": 1, "b": 2, "a": 3, "r": 4}, names) == ["a", "z"]


class Failing:
    """Its call for several items raises ``error``; each item by itself is then unknown."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def permissions_of(self, *args: Any) -> Any:
        raise self.error

    async def permissions(self, *args: Any) -> Any:
        raise PermissionUnknown("unknown")

    async def fetch(self, *args: Any) -> Any:
        raise AssertionError


async def test_the_log_of_a_failed_group_call_takes_only_a_class_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A connector chooses the class name of its error. Mutation: ``type(error).__name__``."""
    canary = "LOG-CANARY-9b2e"
    named = type(f"not a name {canary}", (Exception,), {})
    with caplog.at_level(logging.WARNING):
        await read_group(Failing(named()), make_source(), (ItemRef("i", "docs/i.md"),), lambda: NOW)
    (record,) = [r for r in caplog.records if "several items" in r.getMessage()]
    assert record.fields["error"] == "ConnectorError"  # type: ignore[attr-defined]
    assert canary not in str(vars(record))
