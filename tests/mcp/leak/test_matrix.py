"""The matrix over the tools (M10-8 criteria 1 and 2): for each condition that hides an item, the
whole answer of each tool is the one of a catalog without the item. Real PostgreSQL, OpenSearch,
Zoekt and S3. SYNTHETIC DATA ONLY.

``before``, ``control`` and ``after`` as in ``tests/api/leak/test_matrix.py``, whose questions and
checks these are. What a call can do that a request to a route cannot is say in more ways which
sources it means: by the header, by the argument ``sources``, by the argument under a header that
names more, and by the empty list. Each is a case here, in one of the two protocol modes. By the
header every condition is asked; by the others those that differ in the item's source. The forms of
a question that only the route tells apart are left to the suite of the routes.

The service's other condition, its identity disabled between two requests, is in
``test_same_rules.test_a_change_shows_in_the_next_request``.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

import pytest

from tests.api.leak.marks import Mark, leaks
from tests.api.leak.oracle import Log, Seen, Watch, alike, every_log, missing
from tests.api.leak.surface import Question, Run, read, related, search
from tests.api.leak.test_matrix import (
    check_before,
    check_unknown,
    visible_questions,
)
from tests.api.leak.world import (
    NEVER,
    SERVICE,
    STILL_THERE,
    UNREADABLE,
    ApiLeakWorld,
    App,
)
from tests.mcp.leak.surface import McpApp, McpSurface, by
from tests.mcp.support import LEGACY, MODES
from tests.search.leak.canaries import WORD, issued, problems
from tests.search.leak.world import CONDITIONS

pytestmark = pytest.mark.anyio


@dataclass
class Case:
    """A run after the hiding, and the run whose answers before it must be the same."""

    name: str
    surface: McpSurface
    after: Run
    before: Run
    warned: Sequence[str]
    asked: list[Question]
    conditions: Collection[str] = tuple(CONDITIONS)


BY_HEADER, NARROWED = "the header names one source", "the argument names one of the header's"


def cases(world: ApiLeakWorld, mcp: McpSurface) -> list[Case]:
    main, disabled, outside = world.main, world.disabled, world.outside
    alice, service = Run("alice"), Run(SERVICE, kind="service")
    unverified, narrowed = "permission_unverified", "scope_incomplete"
    argument, legacy = by(mcp, "argument"), by(mcp, "argument", mode=LEGACY)
    wide = by(mcp, "narrowed", wide=f",{disabled},{outside},{NEVER}")
    one = alice.over(main)
    every = visible_questions(world)
    # One of each tool, the extracted text, and an unknown revision.
    extracted = [one for one in every if ("form", "extracted") in one.params][:2]
    some = [every[3], every[6], every[13], every[-1], *extracted]
    # Which source an item is in is what these cases turn on.
    scoped = frozenset({"disabled", "outside", "revoked"})
    return [
        Case(BY_HEADER, mcp, one, one, [], every),
        Case(NARROWED, wide, one, one, [], some, scoped),
        Case("the argument names one source", legacy, one, one, [], some, scoped),
        Case(
            "the argument names the disabled source",
            legacy,
            alice.over(main, disabled),
            alice.over(main, NEVER),
            [narrowed],
            some,
            scoped,
        ),
        Case("a service, all it is entitled to", mcp, service, service, [unverified], some, scoped),
        Case(
            "a service names a source it is not entitled to",
            argument,
            service.over(main, outside),
            service.over(main, NEVER),
            [narrowed, unverified],
            some,
            scoped,
        ),
    ]


def shows_the_visible(world: ApiLeakWorld, case: Case, answers: Sequence[Seen]) -> None:
    """No comparison is of two empty answers."""
    if len(answers) > 6:
        check_before(world, answers, case.warned)
        return
    ids = [str(asset) for asset in world.visible]
    found, around, item, unknown, *extracted = (json.loads(seen.answer.body) for seen in answers)
    for body in extracted:
        assert (body["status"], body["results"][0]["asset"] in ids) == ("ok", True)
        assert body["warnings"] == list(case.warned)
    assert [result["asset"] for result in found["results"]] == ids
    assert len(around["edges"]) == 2 * len(CONDITIONS) + 2
    assert item["results"][0]["asset"] in ids
    for body in (found, around, item, unknown):
        assert body["warnings"] == list(case.warned)


async def controls(world: ApiLeakWorld, watch: Watch) -> dict[str, str]:
    """While each hidden item may be seen, the tools show its canaries: a search, the item by its
    id, and its edges. Gives the current revision of each item by its name."""
    revisions = {}
    runs = {world.control(each) for each in world.hidden}
    found = {run: (await watch.ask(run, search(WORD, limit="50"))).answer.text for run in runs}
    for each in world.hidden:
        run = world.control(each)
        shown: list[Mark] = [each.asset, *each.shown]
        assert leaks(found[run], shown) == shown, each.name
        whole = (await watch.ask(run, read(each.asset, range=each.place))).answer
        assert leaks(whole.text, shown) == shown, each.name
        asked = read(each.asset, range=each.place, form="extracted")
        extracted = (await watch.ask(run, asked)).answer
        assert leaks(extracted.text, shown) == shown, each.name
        revisions[each.name] = json.loads(whole.body)["results"][0]["citation"]["revision"]
        around = (await watch.ask(run, related(each.asset))).answer
        edge: list[Mark] = [each.item.marks["title"], *each.links[1:2]]
        assert leaks(around.text, edge) == edge, each.name
    return revisions


async def no_source(world: ApiLeakWorld, app: App, mcp: McpSurface, log: Log) -> list[Seen]:
    """``sources: []`` finds nothing, of the visible part either, and asks no engine and no store:
    with no header and under one that names every source, for a user and for a service."""
    first, *_, last = world.planned()
    items: list[UUID] = [world.visible[0], first, last]
    asked = [search(WORD), *[question(item) for item in items for question in (read, related)]]
    everything = f"{world.main},{world.disabled},{world.outside}"
    answers: list[Seen] = []
    spent = app.spent()[1:]
    for surface in (
        by(mcp, "argument"),
        by(mcp, "narrowed", wide=everything, mode=LEGACY),
    ):
        watch = Watch(surface, log)
        watch.marks = await world.marks()
        for run in (Run("alice", ""), Run(SERVICE, "", "service")):
            found, *gone = await watch.all(run, asked)
            body = json.loads(found.answer.body)
            assert (body["results"], body["more"]) == ([], False)
            assert all(map(missing, gone))
            answers += [found, *gone]
    assert app.spent()[1:] == spent
    return answers


async def test_a_hidden_item_changes_no_answer(leak: ApiLeakWorld, app: McpApp) -> None:
    asked = cases(leak, app.mcp)
    planned = leak.planned()
    absent = [read(asset) for asset in planned]
    absent += [read(asset, form="extracted") for asset in planned]
    with every_log() as log:
        watches = {case.name: Watch(case.surface, log) for case in asked}
        before = {
            case.name: await watches[case.name].all(case.before, case.asked) for case in asked
        }
        for case in asked:
            shows_the_visible(leak, case, before[case.name])
        # What the header names beside the argument is as if it were not there.
        header = dict(zip(asked[0].asked, before[BY_HEADER], strict=True))
        alike([header[one] for one in asked[1].asked], before[NARROWED], asked[1].asked)
        never = await watches[BY_HEADER].all(leak.alice(), absent)
        assert all(map(missing, never))
        nothing = await no_source(leak, app, app.mcp, log)

        await leak.add_hidden()
        assert {each.asset for each in leak.hidden} == set(planned)
        assert len(leak.hidden) == 2 * len(CONDITIONS)
        assert problems(issued()) == []
        revisions = await controls(leak, watches[BY_HEADER])
        # Each may be seen now, by those who name its source.
        assert await no_source(leak, app, app.mcp, log) == nothing

        await leak.hide()
        marks = await leak.marks()
        refused = {}
        for mode in MODES:
            one = await Watch(by(app.mcp, "header", mode=mode), log).ask(leak.alice(), read(NEVER))
            assert missing(one)
            refused[mode] = one.answer
        assert {seen.answer for seen in never} == {refused[app.mcp.mode]}
        for case in asked:
            watch = watches[case.name]
            watch.marks = marks
            alike(before[case.name], await watch.all(case.after, case.asked, case.name), case.asked)
            unknown = await watch.ask(case.after, read(leak.visible[0], revision="never"))
            check_unknown(unknown, case.warned)
            for each in leak.hidden:
                if each.condition in STILL_THERE or each.condition not in case.conditions:
                    continue
                named = f"{case.name}, {each.name}"
                spent = app.spent()[1:]
                questions = [read(each.asset), related(each.asset)]
                questions.append(read(each.asset, form="extracted"))
                gone = await watch.all(case.after, questions, named)
                assert {seen.answer for seen in gone} == {refused[case.surface.mode]}, named
                expected = refused[case.surface.mode]
                if each.condition in UNREADABLE:
                    expected = unknown.answer
                for form in ({}, {"form": "extracted"}):
                    pin = read(each.asset, revision=revisions[each.name], **form)
                    pinned = await watch.ask(case.after, pin, named)
                    assert pinned.answer == expected, (named, form)
                assert app.spent()[1:] == spent, named
    assert set(refused) == set(MODES)
    assert len(app.peers) == 1
