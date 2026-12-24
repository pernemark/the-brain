"""Rules that the leak suite of the read API holds the routes to, asked of the tools (M10-8 criteria
1, 3, 4, 6 and 8). Real PostgreSQL, OpenSearch, Zoekt and S3. SYNTHETIC DATA ONLY.

The first three are the tests of ``tests/api/leak`` themselves over this transport, by reference and
not as a copy, so that a rule exists once. Chosen are those whose outcome passes through code of
``brain.mcp``: what a status or a refusal tells apart, and what could be kept from one request to
the next. What one answer holds (``test_read``, ``test_related``, ``test_search``) and a change
during a request are the route's alone: the tool gives its bytes, which
``tests/mcp/test_same_answer.py`` and the matrix here show.

The two open defects of the code search are carried over by the names that the suite of the routes
gives them (M08-24, issue #563): :data:`LEFT_OUT` and ``test_the_open_defect_of_one_failing_table``.
Closing them there closes them here.
"""

from __future__ import annotations

from functools import partial
from typing import Any

import pytest

from tests.api.leak import test_between_requests, test_failures, test_refusals
from tests.api.leak.oracle import Seen, Watch, alike, every_log
from tests.api.leak.target import EVERYONE, EXTRA, add_target, groups, questions
from tests.api.leak.test_failures import (
    LEFT_OUT,
    STORE,
    TABLES,
    Fails,
    engine_failures,
    failing,
    failure,
    of_table,
    quiet,
)
from tests.api.leak.world import ApiLeakWorld
from tests.api.run_support import UNAVAILABLE_BODY
from tests.mcp.leak.surface import McpApp, serving_mcp
from tests.search.leak.test_failures import FAILURES
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio


async def test_a_change_shows_in_the_next_request(leak: ApiLeakWorld, app: McpApp) -> None:
    """Criteria 1 and 4, on one connection: a revocation, a deletion, a retired collection, a
    disabled source, a changed group, a shorter window and a disabled service."""
    await test_between_requests.test_a_change_shows_in_the_next_request(leak, app)
    assert len(app.peers) == 1


async def test_every_refusal_is_one_answer(leak: ApiLeakWorld, legacy: McpApp) -> None:
    """Criterion 3: the 400, 401, 403, 404, 429 and 503 for a hidden and for a missing item."""
    await test_refusals.test_every_refusal_is_one_answer(leak, legacy)


async def test_the_open_defect_of_one_failing_table(leak: ApiLeakWorld, app: McpApp) -> None:
    await test_failures.test_the_open_defect_of_one_failing_table(leak, app)


async def raising(*_: Any) -> Any:
    raise failure(RuntimeError)


async def test_an_error_never_tells(
    leak: ApiLeakWorld, app: McpApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 8: every request to an engine, every failure of the store, the whole database and
    each of its tables, and an exception that the read API lets through. A tool sees of a failure
    the route's status alone, so an engine fails here in two ways, away and with an answer nobody
    understands: the suite of the routes has them all."""
    some = {name: FAILURES[name] for name in ("refused", "malformed")}
    monkeypatch.setattr("tests.api.leak.test_failures.FAILURES", some)
    url, alone = leak.both.world.connect.url, EVERYONE.over(leak.disabled)
    connections = app.reads.config.connections
    whole_search, _, around, _, item, _, edges = questions(leak, leak.planned()[0])
    asked = [whole_search, around, item, edges]
    tables: dict[str, Fails] = {
        "all of it": lambda number, _: number == 0,
        **{table: of_table(table) for table in TABLES},
    }

    async def failures(marks: Any) -> dict[str, list[Seen]]:
        engines = partial(engine_failures, leak, marks=marks, serve=serving_mcp)
        found = {f"{name}, a": [seen] for name, seen in (await engines(EVERYONE)).items()}
        for name, seen in (await engines(alone, left_out=LEFT_OUT)).items():
            found[f"{name}, b"] = [seen]
        with every_log() as log:
            watch = Watch(app.surface, log)
            watch.marks = marks
            for kind in STORE:
                app.store.failure = failure(kind)
                found[kind.__name__] = await watch.all(EVERYONE, asked, kind.__name__)
            app.store.failure = None
            for table, fails in tables.items():
                app.reads.configure(connections=failing(url, fails)[0])
                found[table] = await watch.all(EVERYONE, asked, table)
            app.reads.configure(connections=connections)
            with monkeypatch.context() as patch:
                patch.setattr("brain.mcp.server.get", raising)
                found["the call itself"] = await watch.all(EVERYONE, asked, "the call itself")
        for name, answers in found.items():
            quiet(answers, name)
        return found

    before = await failures({})
    for name in ("all of it", "the call itself"):
        assert {seen.answer.body for seen in before[name]} == {UNAVAILABLE_BODY}, name
    await add_target(leak)
    groups(app, ALICE, EXTRA)
    for question in asked:
        assert (await app.surface.ask(EVERYONE, question)).status == 200, question
    groups(app, ALICE)
    after = await failures(await leak.marks())
    assert set(after) == set(before)
    for name, answers in before.items():
        if name in TABLES:  # the log can name the statement that failed (amendment to M10-6)
            assert [s.answer for s in after[name]] == [s.answer for s in answers], name
        else:
            repeated = asked if len(answers) == len(asked) else asked[:1]
            alike(answers, after[name], repeated)
