"""Jira passes the connector contract kit (M06-7 criteria 2 and 3, decision 3). Synthetic."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime

import pytest

from brain.connectors.jira.connector import JiraConnector, factory
from brain.core.connector_api import (
    MAX_TITLE_BYTES,
    PUBLIC,
    CheckedConnector,
    Checkpoint,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    PermissionUnknown,
    Registry,
    Source,
)
from brain.testing.connector_contract import ContractFailure, Scenario, run_contract

from .kit_scenario import (
    ACTIONS,
    EDIT,
    HOUR,
    MOVE,
    World,
    missing_comments,
    scenario,
    stamp_of,
    t,
)
from .server import auth, group, source, user, values
from .site import ALL_ITEMS, COMMENTS, PROJECTS, live, small_site

pytestmark = pytest.mark.anyio


def checked(make: object) -> CheckedConnector:
    registry = Registry()
    registry.register("jira", make)  # type: ignore[arg-type]
    return registry.get("jira")()


async def test_kit_synthetic_reads() -> None:
    world = World()
    given = scenario(world)
    assert missing_comments(given) == []
    report = await run_contract(world.make_connector, given)
    assert report.steps == len(ACTIONS)
    assert report.fetched > 0
    assert report.evidence > 0
    assert report.too_large >= 1
    assert report.permission_unknown >= 1
    assert report.rate_limited == 4
    # The connector never reports ``deleted`` (decision 3): reconcile observes it.
    assert report.left_deleted == 0
    connector = checked(world.make_connector)
    found = (await connector.discover(given.source)).discovery
    listed = {item.ref.external_id for item in found.items}
    assert not listed & {"20009", "comment:30009"}
    for ref in (
        ItemRef("20009", "ALPHA/ALPHA-9"),
        ItemRef("comment:30009", "ALPHA/ALPHA-9/comment-30009"),
    ):
        with pytest.raises(ItemGone):
            await connector.fetch(given.source, ref)
        with pytest.raises((ItemGone, PermissionUnknown)):
            await connector.permissions(given.source, ref)
    for item in found.items:
        evidence = await connector.permissions(given.source, item.ref)
        assert PUBLIC not in values(evidence)
    # Rule 18: every title is cleaned and bounded.
    titles = {}
    for ident in ("20011", "20012", "20013"):
        titles[ident] = (await connector.fetch(given.source, ItemRef(ident, "ALPHA/x"))).title
    assert titles["20011"] == "ALPHA-11 nulsummary"
    assert titles["20012"] == "ALPHA-12 lone  surrogate"
    assert len((titles["20013"] or "").encode()) == MAX_TITLE_BYTES
    with pytest.raises(ItemTooLarge):
        await connector.fetch(given.source, ItemRef("20010", "ALPHA/ALPHA-10"))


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


async def test_an_unedited_comment_of_a_moved_issue_turns_the_kit_red() -> None:
    world = World()

    def move(w: World) -> None:
        note = w.model.issues["20007"].comments["30007"]
        body, updated = note.body, note.updated
        MOVE.apply(w)
        note.body, note.updated = body, updated

    actions = tuple(replace(a, apply=move) if a is MOVE else a for a in ACTIONS)
    with pytest.raises(ContractFailure, match=r"^\[key-unique\]"):
        await run_contract(world.make_connector, scenario(world, actions))


async def test_without_the_snapshot_flag_the_kit_is_red() -> None:
    world = World()
    with pytest.raises(ContractFailure, match=r"^\[replay-earlier\]"):
        await run_contract(world.make_connector, scenario(world, snapshot=False))


async def test_a_comment_left_out_of_a_step_is_noticed() -> None:
    given = scenario(World())
    steps = list(given.steps)
    principals = {k: v for k, v in steps[2].principals.items() if k != "comment:30003"}
    steps[2] = replace(steps[2], principals=principals)
    assert missing_comments(replace(given, steps=steps)) == ["role-group:comment:30003"]


class Leaky(JiraConnector):
    """Answers one comment of the 404 project with evidence."""

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        try:
            return await super().permissions(source, item_ref)
        except PermissionUnknown:
            if item_ref.external_id != "comment:30007":
                raise
            return PermissionEvidence(frozenset(), stamp_of(1))


async def test_evidence_for_a_comment_of_a_404_project_turns_the_kit_red() -> None:
    world = World()
    with pytest.raises(ContractFailure, match=r"^\[unknown-permission\]"):
        await run_contract(lambda: Leaky(world.reads, world.ticks), scenario(world))


async def _pass(world: World, checkpoint: Checkpoint | None) -> tuple[dict[str, str], Checkpoint]:
    connector = checked(world.make_connector)
    found: dict[str, str] = {}
    while True:
        batch = await connector.changes(world.source(), checkpoint)
        found.update({c.external_id: c.change_key for c in batch.changes})
        checkpoint = batch.next_checkpoint
        if batch.complete:
            return found, checkpoint


async def test_stamp_rule() -> None:
    """Decision 3's windows, passes driven by hand. ``since[j]`` is what pass ``j`` reads."""
    world = World()
    checkpoint: Checkpoint | None = None
    read: dict[int, dict[str, str]] = {}
    since: dict[int, str | None] = {}
    edits = {2: ("20001", t(2) - 48 * HOUR), 3: ("20002", t(2) - 36 * HOUR)}
    edits[4] = ("20005", t(3) - 48 * HOUR)
    for j in range(1, 7):
        world.ticks.now = t(j)
        if j in edits:
            ident, world.stamp.now = edits[j]
            world.model.edit(ident, comments=ident != "20005")
        since[j] = None if checkpoint is None else json.loads(checkpoint.value)["since"]
        read[j], checkpoint = await _pass(world, checkpoint)

    def date(moment: datetime) -> str:
        return moment.strftime("%Y-%m-%d %H:%M")

    assert since[1] is None
    assert since[2] == since[3] == date(t(1) - 36 * HOUR)
    for j in range(3, 7):
        assert since[j] == date(t(j - 2) - 36 * HOUR)
    assert "20001" in read[2]  # step 2: passes 2 and 3 both read it
    assert "20001" in read[3]
    assert "20002" in read[3]  # stamped t_2 - 36h: again by pass 4
    assert "20002" in read[4]
    assert "20005" in read[4]  # stamped t_3 - 48h: once
    assert "20005" not in read[5]
    # An unchanged comment of an issue changed later is listed again with its same key.
    assert read[4]["comment:30005"] == read[1]["comment:30005"]


async def test_factory_reads_hide_secured(caplog: pytest.LogCaptureFixture) -> None:
    """Criterion 3: the factory's connector (``UNDOCUMENTED`` reads) on the synthetic site."""
    model = small_site()
    model.level_groups, model.level_users = ["secretgroup"], ["u-secret"]
    # The holders exist at the site, so reads that named them would give evidence.
    model.members["secretgroup"] = ["u-secret"]
    model.active["u-secret"] = True
    model.projects["10001"].anyone = True
    transport = live(model)
    given = source(transport, *model.configured)
    connector = checked(factory)
    caplog.set_level(logging.DEBUG)
    found = (await connector.discover(given)).discovery
    assert {item.ref.external_id for item in found.items} == set(ALL_ITEMS)
    batch = await connector.changes(given, None)
    assert batch.complete
    assert {c.external_id for c in batch.changes} == set(ALL_ITEMS) - set(PROJECTS)
    seen = [f"{found!r}", f"{batch!r}"]
    alpha = {group("staff"), group("devs"), user("u-dan")}
    want = dict.fromkeys(ALL_ITEMS, alpha)
    for ident in ("project:10001", "21001", "21002", "comment:31001"):
        want[ident] = {auth()}
    want["comment:30002"] = {user("u-ann"), user("u-cat")}
    want["comment:30003"] = {group("devs")}
    secured = {"20004", "comment:30004"}
    assert secured <= set(COMMENTS) | set(want)
    for item in found.items:
        assert item.status == "available"
        fetched = await connector.fetch(given, item.ref)
        seen.append(f"{fetched!r}")
        if item.ref.external_id in secured:
            with pytest.raises(PermissionUnknown) as refused:
                await connector.permissions(given, item.ref)
            seen.append(f"{refused.value!r} {refused.value}")
            continue
        evidence = await connector.permissions(given, item.ref)
        assert values(evidence) == want[item.ref.external_id], item.ref.external_id
        assert PUBLIC not in values(evidence)
    for record in caplog.records:
        seen.append(f"{record.getMessage()} {getattr(record, 'fields', '')} {record.args}")
    text = " ".join(seen)
    assert not [mark for mark in ("secretgroup", "u-secret") if mark in text]
