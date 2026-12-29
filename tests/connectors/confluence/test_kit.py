"""Confluence passes the connector contract kit (M06-3 criteria 2 and 3, decision 3). Synthetic."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

import pytest

from brain.connectors.confluence.connector import UNDOCUMENTED, ConfluenceConnector
from brain.connectors.confluence.space_reads import DocumentedReads
from brain.core.connector_api import (
    MAX_TITLE_BYTES,
    PUBLIC,
    CheckedConnector,
    Checkpoint,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionUnknown,
    Registry,
)
from brain.testing.connector_contract import ContractFailure, Scenario, run_contract

from .kit_scenario import (
    ACTIONS,
    EDIT,
    HOUR,
    World,
    scenario,
    stamp_of,
    t,
)
from .model import ALL_ITEMS, live, never_sleep, small_site
from .server import INSTANCE, factory, source

pytestmark = pytest.mark.anyio


def checked(world: World) -> CheckedConnector:
    registry = Registry()
    registry.register("confluence", world.make_connector)
    return registry.get("confluence")()


async def test_kit_synthetic_reads() -> None:
    world = World()
    given = scenario(world)
    report = await run_contract(world.make_connector, given)
    assert report.steps == len(ACTIONS)
    assert report.fetched > 0
    assert report.evidence > 0
    assert report.too_large >= 1
    assert report.permission_unknown >= 1
    assert report.rate_limited == 4
    # The connector never reports ``deleted`` (decision 3): reconcile observes it.
    assert report.left_deleted == 0
    connector = checked(world)
    found = (await connector.discover(given.source)).discovery
    listed = {item.ref.external_id for item in found.items}
    assert "1008" not in listed
    ref = ItemRef("1008", "ALPHA/x")
    with pytest.raises(ItemGone):
        await connector.fetch(given.source, ref)
    with pytest.raises((ItemGone, PermissionUnknown)):
        await connector.permissions(given.source, ref)
    for item in found.items:
        if item.ref.external_id == "1103":
            with pytest.raises(ItemDenied):
                await connector.permissions(given.source, item.ref)
            continue
        evidence = await connector.permissions(given.source, item.ref)
        assert PUBLIC not in {p.value for p in evidence.principals}
    # Security note 1: a paged restriction listing is never followed to a later page.
    asked = [url for url in world.transport.urls_asked() if "/restriction/" in url]
    assert asked
    assert not [url for url in asked if "start=" in url]
    # Rule 18: every title is cleaned.
    titles = {}
    for ident in ("1201", "1202", "1203"):
        titles[ident] = (await connector.fetch(given.source, ItemRef(ident, "ALPHA/x"))).title
    assert titles["1201"] == "nultitle"
    assert titles["1202"] == "lone  surrogate"
    assert len((titles["1203"] or "").encode()) == MAX_TITLE_BYTES
    with pytest.raises(ItemTooLarge):
        await connector.fetch(given.source, ItemRef("att2003", "ALPHA/x"))


def _edit_second(*, formula_of_step_one: bool) -> tuple[World, Scenario]:
    """The edit step moved to step 2, stamped ``t_2 - 48h`` (or step 1's ``t_1 - 48h``)."""
    world = World()
    rest = tuple(a for a in ACTIONS[1:] if a is not EDIT)
    at = stamp_of(1) if formula_of_step_one else t(2) - 48 * HOUR

    def stamp(step: int, name: str) -> datetime:
        return at if name == "edit" else stamp_of(step)

    return world, scenario(world, (ACTIONS[0], EDIT, *rest), stamp=stamp)


@pytest.mark.parametrize(
    ("formula_of_step_one", "rule"), [(False, "key-unique"), (True, "changes-complete")]
)
async def test_an_edit_in_step_two_turns_the_kit_red(formula_of_step_one: bool, rule: str) -> None:
    world, given = _edit_second(formula_of_step_one=formula_of_step_one)
    with pytest.raises(ContractFailure, match=rf"^\[{rule}\]"):
        await run_contract(world.make_connector, given)


async def test_a_stamp_past_the_next_window_turns_the_kit_red() -> None:
    world = World()

    def stamp(step: int, name: str) -> datetime:
        return t(step - 1) - 36 * HOUR if name == "edit" else stamp_of(step)

    with pytest.raises(ContractFailure, match=r"^\[key-unique\]"):
        await run_contract(world.make_connector, scenario(world, stamp=stamp))


async def test_without_the_snapshot_flag_the_kit_is_red() -> None:
    world = World()
    with pytest.raises(ContractFailure, match=r"^\[replay-earlier\]"):
        await run_contract(world.make_connector, scenario(world, snapshot=False))


async def _pass(world: World, checkpoint: Checkpoint | None) -> tuple[set[str], Checkpoint]:
    connector = checked(world)
    found: set[str] = set()
    while True:
        batch = await connector.changes(world.source(), checkpoint)
        found.update(change.external_id for change in batch.changes)
        checkpoint = batch.next_checkpoint
        if batch.complete:
            return found, checkpoint


async def test_stamp_rule() -> None:
    """Decision 3's windows, passes driven by hand. ``checkpoints[j]`` is what pass ``j`` reads."""
    world = World()
    checkpoint: Checkpoint | None = None
    read: dict[int, set[str]] = {}
    since: dict[int, str | None] = {}
    edits = {2: ("1001", t(2) - 48 * HOUR), 3: ("1005", t(2) - 36 * HOUR)}
    edits[4] = ("1004", t(3) - 48 * HOUR)
    for j in range(1, 7):
        world.ticks.now = t(j)
        if j in edits:
            ident, world.stamp.now = edits[j]
            world.model.edit(ident)
        since[j] = None if checkpoint is None else json.loads(checkpoint.value)["since"]
        read[j], checkpoint = await _pass(world, checkpoint)

    def date(moment: datetime) -> str:
        return moment.strftime("%Y-%m-%d %H:%M")

    assert since[1] is None
    assert since[2] == since[3] == date(t(1) - 36 * HOUR)
    for j in range(3, 7):
        assert since[j] == date(t(j - 2) - 36 * HOUR)
    assert "1001" in read[2]  # step 2: passes 2 and 3 both read it
    assert "1001" in read[3]
    assert "1005" in read[3]  # stamped t_2 - 36h: again by pass 4
    assert "1005" in read[4]
    assert "1004" in read[4]  # stamped t_3 - 48h: once
    assert "1004" not in read[5]


def _strings(value: object) -> str:
    return f"{value!r} {value}"


async def test_factory_reads_hide_everything(caplog: pytest.LogCaptureFixture) -> None:
    """Criterion 3: the factory's connector on the synthetic site of a Confluence before 9.1."""
    model = small_site()
    model.restrict("1002", users=["u-dan"], groups=["devs"])
    transport = live(model)
    given = source(transport, *model.configured)
    connector = factory()
    caplog.set_level(logging.DEBUG)
    found = (await connector.discover(given)).discovery
    assert {item.ref.external_id for item in found.items} == set(ALL_ITEMS)
    seen: list[str] = [_strings(found)]
    for item in found.items:
        assert item.status == "available"
        fetched = await connector.fetch(given, item.ref)
        seen.append(_strings(fetched))
        with pytest.raises(PermissionUnknown) as refused:
            await connector.permissions(given, item.ref)
        seen.append(_strings(refused.value))
    for record in caplog.records:
        seen.append(f"{record.getMessage()} {getattr(record, 'fields', '')} {record.args}")
    text = " ".join(seen)
    principal_marks: Sequence[str] = ("confluence:user/", "u-dan", "u-ann", PUBLIC + "'")
    assert not [mark for mark in principal_marks if mark in text]


@dataclass
class _NineOne(World):
    """The kit's world with the factory's own reads: what the scenario changes in ``reads`` is
    put on the synthetic 9.1 site before each request."""

    def __post_init__(self) -> None:
        super().__post_init__()

        async def follow(url: str) -> None:
            self.model.viewers = {key: self.reads.granted(key) for key in self.model.spaces}
            self.transport.fail = {f"/space/{k}/permissions": 403 for k in self.reads.broken}

        self.transport.hook = follow

    def make_connector(self) -> ConfluenceConnector:
        return ConfluenceConnector(DocumentedReads(UNDOCUMENTED), self.ticks, never_sleep)


async def test_kit_with_the_factory_s_own_reads() -> None:
    """No user has a state, so the scenario's users are in no evidence."""
    world = _NineOne()
    given = scenario(world)
    people = f"confluence:user/{INSTANCE}/"
    steps = [
        replace(
            step,
            principals={
                item: frozenset(p for p in found if not p.startswith(people))
                for item, found in step.principals.items()
            },
        )
        for step in given.steps
    ]
    report = await run_contract(world.make_connector, replace(given, steps=steps))
    assert report.steps == len(ACTIONS)
    assert report.evidence > 0
    assert report.permission_unknown >= 1
    assert report.rate_limited == 4
    assert any("/permissions/group/" in url for url in world.transport.urls_asked())
