"""A change made while a request runs (M10-6 criterion 8, D13). Real PostgreSQL, OpenSearch, Zoekt
and S3. SYNTHETIC DATA ONLY.

What is claimed: a request reads one snapshot of the catalog, taken when its connection is
borrowed. A change committed before that is in this answer; one committed after it is in the next
answer, and this one is wholly the old one, never a mixture. So an item can be shown once more by
a request that was already running when it was hidden, for no longer than the run's hold bound.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from brain.api import run_reads
from brain.api.snapshot import Connection
from brain.search import combined_search
from tests.api.leak.oracle import Watch, alike, every_log
from tests.api.leak.target import CHANGES, EVERYONE, EXTRA, Act, add_target, groups, questions
from tests.api.leak.world import ApiLeakWorld, App
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio


def before_the_snapshot(app: App, patch: pytest.MonkeyPatch, act: Act) -> None:
    """After the caller is authenticated, as the connection is borrowed."""
    del patch
    borrow = app.factory

    @asynccontextmanager
    async def connections() -> AsyncIterator[Connection]:
        await act()
        async with borrow() as conn:
            yield conn

    app.reads.configure(connections=connections)


def before_the_scope(app: App, patch: pytest.MonkeyPatch, act: Act) -> None:
    """The snapshot is taken; nothing of the catalog has been read."""
    del app
    module: Any = run_reads
    original = module.scope_in

    async def changed(*args: Any) -> Any:
        await act()
        return await original(*args)

    patch.setattr(module, "scope_in", changed)


def between_the_engines(app: App, patch: pytest.MonkeyPatch, act: Act) -> None:
    """The documents are verified; the code index has not been asked."""
    del app
    module: Any = combined_search
    original = module.code_candidates

    async def changed(*args: Any, **kwargs: Any) -> Any:
        await act()
        return await original(*args, **kwargs)

    patch.setattr(module, "code_candidates", changed)


# The place, whether the running request sees the change, and the questions that reach it.
PLACES = (
    (before_the_snapshot, True, slice(None)),
    (before_the_scope, False, slice(None)),
    (between_the_engines, False, slice(2)),
)


async def test_a_change_during_a_request(leak: ApiLeakWorld, app: App) -> None:
    groups(app, ALICE, EXTRA)
    asked = questions(leak, leak.planned()[0])
    with every_log() as log:
        watch = Watch(app.surface, log)
        before = await watch.all(EVERYONE, asked)
        target = await add_target(leak)
        shown = await watch.all(EVERYONE, asked)
        marks = await leak.marks()
        for name in ("revoked", *CHANGES):
            for place, seen_now, reached in PLACES:
                case = f"{name}, {place.__name__}"
                for number, question in list(enumerate(asked))[reached]:
                    done: list[str] = []

                    async def act(name: str = name, done: list[str] = done) -> None:
                        if done:
                            return
                        done.append(name)
                        if name == "revoked":
                            await target.revoke()
                        else:
                            await target.sql(CHANGES[name].hide, target.asset)

                    with pytest.MonkeyPatch.context() as patch:
                        place(app, patch, act)
                        watch.marks = marks if seen_now else {}
                        running = await watch.ask(EVERYONE, question, case)
                    app.reads.configure(connections=app.factory)
                    assert done == [name], case
                    expected = before if seen_now else shown
                    alike([expected[number]], [running], [question])
                    watch.marks = marks
                    alike([before[number]], [await watch.ask(EVERYONE, question)], [question])
                    watch.marks = {}
                    if name == "revoked":
                        await target.show()
                    else:
                        await target.sql(CHANGES[name].show, target.asset)
        assert [seen.answer for seen in await watch.all(EVERYONE, asked)] == [
            seen.answer for seen in shown
        ]
