"""The matrix (M10-6 criteria 1, 2 and part of 6): for each condition that hides an item, and for
each operation, the whole answer is the one of a catalog without the item. Real PostgreSQL,
OpenSearch, Zoekt and S3. SYNTHETIC DATA ONLY.

Three answers: ``before``, when only the visible part exists; ``control``, when the hidden part
exists and may be seen, which shows its canaries; ``after``, when each item is hidden in the
catalog and no job has run. One process with one decision cache gives all of them.

Two conditions hide less than the item, and the suite says so instead of leaving them out:

- *a newer revision*: the search may not show the old text; ``read`` and ``related`` rightly show
  the item as it is now;
- *failed* and *skipped*: the caller may see the item, whose current revision could not be read. A
  read of a named revision is ``revision_unavailable``, the same for every revision, and holds
  nothing of the item. Everything else is the 404.

A scope that names a disabled source is narrowed, and the run says ``scope_incomplete``
(M03-3). That answer is compared with the one for a source id that never existed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from tests.api.leak.marks import leaks
from tests.api.leak.oracle import Seen, Watch, alike, every_log, missing
from tests.api.leak.surface import Question, Run, read, related, search
from tests.api.leak.world import NEVER, SERVICE, STILL_THERE, UNREADABLE, ApiLeakWorld, App, Hidden
from tests.search.leak.canaries import WORD, issued, problems
from tests.search.leak.world import CONDITIONS

pytestmark = pytest.mark.anyio


def visible_questions(world: ApiLeakWorld) -> list[Question]:
    """What is asked about the visible part: every operation at each of its limits."""
    one, two, three = world.visible
    return [
        *[search(WORD, limit=limit) for limit in ("1", "2", "3", "50")],
        *[related(one, depth=depth, limit="200") for depth in ("1", "2", "3")],
        *[related(one, depth="3", limit=limit) for limit in ("1", "5", "28", "29")],
        related(two, depth="3", limit="200"),
        related(three, depth="2", limit="200"),
        *[read(asset) for asset in world.visible],
        read(one, range="lines=1"),
        read(one, revision="old"),
        read(one, revision="skipped"),
        read(one, form="extracted"),
        read(one, range="lines=1", form="extracted"),
        read(one, revision="old", form="extracted"),
        read(one, revision="skipped", form="extracted"),
        read(one, revision="never"),
    ]


def hidden_questions(each: Hidden) -> list[Question]:
    return [
        read(each.asset),
        read(each.asset, range=each.place),
        read(each.asset, start="0", limit="1"),
        related(each.asset),
        related(each.asset, depth="3", types="links_to"),
        read(each.asset, form="extracted"),
        read(each.asset, range=each.place, form="extracted"),
        read(each.asset, start="0", limit="1", form="extracted"),
    ]


def pinned_questions(each: Hidden, current: str) -> list[Question]:
    return [
        read(each.asset, revision=revision, **given)
        for revision in (current, "old", "skipped", "never")
        for given in (
            {},
            {"range": each.place},
            {"form": "extracted"},
            {"range": each.place, "form": "extracted"},
        )
    ]


async def controls(world: ApiLeakWorld, watch: Watch) -> dict[str, str]:
    """While each hidden item may be seen, every operation shows what it can show of it. Gives
    the current revision of each item by its name."""
    revisions: dict[str, str] = {}
    found = {
        run: (await watch.ask(run, search(WORD, limit="50"))).answer.text
        for run in {world.control(each) for each in world.hidden}
    }
    around = (
        await watch.ask(
            Run("alice").over(world.main, world.disabled, world.outside),
            related(world.visible[0], depth="2", limit="200"),
        )
    ).answer.text
    for each in world.hidden:
        run = world.control(each)
        assert leaks(found[run], [each.asset, *each.shown]) == [each.asset, *each.shown], each.name
        whole = (await watch.ask(run, read(each.asset))).answer
        there = (await watch.ask(run, read(each.asset, range=each.place))).answer
        body = json.loads(whole.body)
        assert (whole.status, body["status"]) == (200, "ok"), each.name
        assert leaks(there.text, each.shown) == each.shown, each.name
        # So does its extracted text: the comparisons with ``form`` are not of empty answers.
        asked = read(each.asset, range=each.place, form="extracted")
        extracted = (await watch.ask(run, asked)).answer
        assert json.loads(extracted.body)["status"] == "ok", each.name
        assert leaks(extracted.text, each.shown) == each.shown, each.name
        revisions[each.name] = revision = body["results"][0]["citation"]["revision"]
        for named, status in ((revision, "ok"), ("old", "ok"), ("skipped", "revision_unavailable")):
            pinned = (await watch.ask(run, read(each.asset, revision=named))).answer
            if named == "old" and each.item.shard is None:
                status = "ok"
            assert json.loads(pinned.body)["status"] == status, (each.name, named)
        edges = (await watch.ask(run, related(each.asset, depth="1"))).answer
        shown = [each.item.marks["title"], *each.links[1:2]]
        assert leaks(edges.text, shown) == shown, each.name
        if run.who == "alice" and each.condition not in STILL_THERE:
            assert leaks(around, [each.asset, *each.links]) == [each.asset, *each.links], each.name
    return revisions


@dataclass
class Case:
    """A run after the hiding, and the run whose answers before it must be the same."""

    name: str
    after: Run
    before: Run
    warned: Sequence[str]


ALL_FORMS = "the scope leaves two sources out"
"""The run that asks for a hidden item in every form; the others ask in three."""


def cases(world: ApiLeakWorld) -> list[Case]:
    main, disabled, outside = world.main, world.disabled, world.outside
    alice, service = Run("alice"), Run(SERVICE, kind="service")
    unverified, narrowed = "permission_unverified", "scope_incomplete"
    return [
        Case(ALL_FORMS, alice.over(main), alice.over(main), []),
        Case(
            "the scope names the disabled source",
            alice.over(main, disabled),
            alice.over(main, NEVER),
            [narrowed],
        ),
        Case("a service, all it is entitled to", service, service, [unverified]),
        Case(
            "a service names a source it is not entitled to",
            service.over(main, outside),
            service.over(main, NEVER),
            [narrowed, unverified],
        ),
    ]


async def test_a_hidden_item_changes_no_answer(leak: ApiLeakWorld, app: App) -> None:
    visible = visible_questions(leak)
    everything = Run("alice")  # no scope named: every enabled source
    with every_log() as log:
        watch = Watch(app.surface, log)
        planned = leak.planned()
        absent = [question(asset) for asset in planned for question in (read, related)]
        absent += [read(asset, revision="old") for asset in planned]
        absent += [read(asset, form="extracted") for asset in planned]
        before = {case.name: await watch.all(case.before, visible) for case in cases(leak)}
        whole = await watch.all(everything, visible)
        never = await watch.all(leak.alice(), absent)
        assert all(map(missing, never))
        for case in cases(leak):
            check_before(leak, before[case.name], case.warned)

        await leak.add_hidden()
        assert {each.asset for each in leak.hidden} == set(planned)
        assert len(leak.hidden) == 2 * len(CONDITIONS)
        assert problems(issued()) == []
        revisions = await controls(leak, watch)

        await leak.hide()
        watch.marks = await leak.marks()
        for case in cases(leak):
            alike(before[case.name], await watch.all(case.after, visible, case.name), visible)
        alike(never, [await _gone(leak, watch, one) for one in absent], absent)
        refused = never[0].answer
        for case in cases(leak):
            unknown = await watch.ask(case.after, read(leak.visible[0], revision="never"))
            check_unknown(unknown, case.warned)
            for each in leak.hidden:
                if each.condition in STILL_THERE:
                    continue
                store, engines = app.spent()[1:]
                forms, pins = hidden_questions(each), pinned_questions(each, revisions[each.name])
                if case.name != ALL_FORMS:
                    forms, pins = [*forms[2:4], forms[-1]], [pins[1], pins[3]]
                asked = await watch.all(case.after, forms, f"{case}, {each.name}")
                assert [seen.answer for seen in asked] == [refused] * len(asked), each.name
                pinned = await watch.all(case.after, pins, f"{case}, {each.name}")
                if each.condition in UNREADABLE:
                    assert [seen.answer for seen in pinned] == [unknown.answer] * len(pinned)
                else:
                    assert [seen.answer for seen in pinned] == [refused] * len(pinned), each.name
                assert app.spent()[1:] == (store, engines), each.name

        await leak.disable_outside()
        alike(whole, await watch.all(everything, visible), visible)


def check_before(world: ApiLeakWorld, answers: Sequence[Seen], warned: Sequence[str]) -> None:
    """The visible part is there, so that no comparison is of two empty answers."""
    bodies = [json.loads(seen.answer.body) for seen in answers]
    assert [seen.answer.status for seen in answers] == [200] * len(answers)
    assert [body["warnings"] for body in bodies] == [list(warned)] * len(bodies)
    ids = [str(asset) for asset in world.visible]
    assert [result["asset"] for result in bodies[3]["results"]] == ids
    assert [(len(body["results"]), body["more"]) for body in bodies[:4]] == [
        (1, True),
        (2, True),
        (3, False),
        (3, False),
    ]
    pages = 2 * len(CONDITIONS)
    assert [len(body["edges"]) for body in bodies[4:7]] == [pages + 1, pages + 2, pages + 2]


async def _gone(world: ApiLeakWorld, watch: Watch, question: Question) -> Seen:
    """The answer for a hidden item, or for one that never was in place of those that a condition
    leaves partly there."""
    partly = {each.asset for each in world.hidden if each.condition in STILL_THERE}
    if dict(question.params).get("revision") is not None:
        partly |= {each.asset for each in world.hidden if each.condition in UNREADABLE}
    if question.item in partly:
        question = Question(question.operation, NEVER, question.params)
    return await watch.ask(world.alice(), question)


def check_unknown(seen: Seen, warned: Sequence[str]) -> None:
    """The answer for a revision that a visible item never had. It is also the answer for every
    revision of an item whose text is hidden and which is itself still there."""
    body = json.loads(seen.answer.body)
    assert (body["status"], body["results"], body["next"]) == ("revision_unavailable", [], None)
    assert body["warnings"] == list(warned)
