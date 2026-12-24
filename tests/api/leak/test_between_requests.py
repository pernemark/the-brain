"""What changes between two requests to one process shows in the next (M10-6 criterion 7, D13).
Real PostgreSQL, OpenSearch, Zoekt and S3. SYNTHETIC DATA ONLY.

The process has one decision cache, and it is warm: the same questions were answered by the same
caller just before each change, with the target shown.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping

import pytest

from brain.api.run_reads import ReadSettings
from brain.core import service_identities
from brain.permissions.permission_policy import Freshness
from tests.api.leak.marks import Mark, leaks
from tests.api.leak.oracle import Seen, Watch, alike, every_log
from tests.api.leak.surface import Question, Run
from tests.api.leak.target import (
    AGE,
    CHANGES,
    EVERYONE,
    EXTRA,
    SERVED,
    Act,
    add_target,
    groups,
    questions,
)
from tests.api.leak.world import SERVICE, ApiLeakWorld, App
from tests.api.run_support import FORBIDDEN_BODY
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

RUNS = (EVERYONE, SERVED)
CARL = Run("carl")


async def test_a_change_shows_in_the_next_request(leak: ApiLeakWorld, app: App) -> None:
    groups(app, ALICE, EXTRA)
    asked = questions(leak, leak.planned()[0])
    with every_log() as log:
        watch = Watch(app.surface, log)
        before = {run: await watch.all(run, asked) for run in (*RUNS, CARL)}
        target = await add_target(leak)
        assert target.questions == asked
        shown = {run: await watch.all(run, asked) for run in RUNS}
        for run in RUNS:
            seen_all(shown[run], target.item.shown)
        hidden_marks = await leak.marks()

        async def check(name: str, hide: Act, show: Act, runs: tuple[Run, ...] = RUNS) -> None:
            await hide()
            watch.marks = hidden_marks
            for run in runs:
                alike(before[run], await watch.all(run, asked, name), asked)
            watch.marks = {}
            await show()
            for run in RUNS:
                again = await watch.all(run, asked, name)
                assert [s.answer for s in again] == [s.answer for s in shown[run]], name

        for name, change in CHANGES.items():
            await check(
                name,
                lambda sql=change.hide: target.sql(sql, target.asset),  # type: ignore[misc]
                lambda sql=change.show: target.sql(sql, target.asset),  # type: ignore[misc]
            )
        await check("revoked", target.revoke, target.show)

        async def held(*names: str) -> None:
            groups(app, *names)

        await check(
            "the caller left the group",
            lambda: held(ALICE),
            lambda: held(ALICE, EXTRA),
            (EVERYONE,),
        )
        whole: ReadSettings = app.reads.app.state.run_reads

        async def window(seconds: int) -> None:
            app.reads.app.state.run_reads = dataclasses.replace(whole, freshness=Freshness(seconds))

        await check(
            "a shorter freshness window, the same cache",
            lambda: window(int(AGE.total_seconds()) // 2),
            lambda: window(whole.freshness.default_seconds),
        )

        # A service that is disabled gets the one refusal for everything.
        await _enabled(leak, False)
        watch.marks = hidden_marks
        refused = [seen.answer for seen in await watch.all(SERVED, asked)]
        assert len(set(refused)) == 1
        assert (refused[0].status, refused[0].body) == (403, FORBIDDEN_BODY)
        watch.marks = {}
        await _enabled(leak, True)
        assert [s.answer for s in await watch.all(SERVED, asked)] == [
            s.answer for s in shown[SERVED]
        ]

    await _in_turn(leak, asked, before[CARL], shown[EVERYONE], hidden_marks, app)


async def _enabled(leak: ApiLeakWorld, value: bool) -> None:
    async with leak.both.world.connect() as conn:
        assert await service_identities.set_enabled(conn, SERVICE, value)


async def _in_turn(
    leak: ApiLeakWorld,
    asked: list[Question],
    without: list[Seen],
    whole: list[Seen],
    marks: Mapping[Mark, str],
    app: App,
) -> None:
    """In a process with a cold cache: two callers in both orders, and one caller's wide scope
    before the narrow one, and after it."""
    narrow = EVERYONE.over(leak.main)
    orders: list[tuple[str, list[tuple[Run, bool]]]] = [
        ("alice, then carl", [(EVERYONE, True), (CARL, False), (EVERYONE, True)]),
        ("carl, then alice", [(CARL, False), (EVERYONE, True), (CARL, False)]),
        ("wide, then narrow", [(EVERYONE, True), (narrow, False), (EVERYONE, True)]),
        ("narrow, then wide", [(narrow, False), (EVERYONE, True), (narrow, False)]),
    ]
    for name, turns in orders:
        async with app.serve(leak.both) as fresh:
            groups(fresh, ALICE, EXTRA)
            with every_log() as log:
                watch = Watch(fresh.surface, log)
                for run, sees in turns:
                    watch.marks = {} if sees else marks
                    alike(whole if sees else without, await watch.all(run, asked, name), asked)


def seen_all(answers: list[Seen], shown: list[str]) -> None:
    """Every operation showed the target: the search, the graph, and the item by its id."""
    texts = [seen.answer.text for seen in answers]
    assert [seen.answer.status for seen in answers] == [200] * len(answers)
    assert leaks(texts[0], shown) == shown
    assert leaks(texts[2], shown[:2]) == shown[:2]
    for text in texts[4:6]:
        assert leaks(text, shown) == shown
    assert json.loads(answers[6].answer.body)["edges"]
