"""An error never tells (M10-6 criterion 11). Real PostgreSQL, OpenSearch, Zoekt and S3; only the
answer named is replaced. SYNTHETIC DATA ONLY.

Every way an engine, the store or the database fails, each with a canary in its message, gives the
same bytes and the same log line with the hidden part there and without it, and never the canary.
The statuses are not pinned here: what a failure of one engine gives is M08's to decide.

That includes a caller of whose sources everything is hidden, repositories too: Zoekt is not asked,
and the tables that decide are read whatever the sources hold (M08-24, issue #563; more ways to
fail in ``test_unread_repositories.py``).
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest

from brain.api.run_identity import ConnectionFactory
from brain.core.content_store import BlobNotFound, ContentIntegrityError, ContentStoreUnavailable
from tests.api.leak.marks import named
from tests.api.leak.oracle import Seen, Watch, alike, every_log, missing
from tests.api.leak.surface import Question, Run, search
from tests.api.leak.target import EVERYONE, EXTRA, add_target, groups, questions
from tests.api.leak.world import ApiLeakWorld, App, Serve, serving
from tests.api.read_support import NOT_FOUND_BODY, query_text
from tests.api.run_support import UNAVAILABLE_BODY
from tests.search.leak.canaries import WORD
from tests.search.leak.test_failures import ENGINES, FAILURES, MARK, Failing
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio


def quiet(answers: Sequence[Seen], case: str) -> None:
    """Neither an answer nor a line of the platform's log holds the text of the failure."""
    for seen in answers:
        assert named(seen.answer.text + repr(seen.lines), {MARK: "the failure"}) == [], case


async def engine_failures(
    leak: ApiLeakWorld,
    run: Run,
    marks: Any,
    serve: Serve = serving,
) -> dict[str, Seen]:
    """The answer to one search for each failure of each request to an engine."""
    found: dict[str, Seen] = {}
    for engine, (paths, _) in ENGINES.items():
        for path in paths:
            for name, (answer, _) in FAILURES.items():
                case = f"{engine}, {path}, {name}"
                transport: dict[str, Any] = {engine: Failing(path, answer)}
                async with serve(leak.both, **transport) as app:
                    groups(app, ALICE)
                    with every_log() as log:
                        watch = Watch(app.surface, log)
                        watch.marks = marks
                        found[case] = await watch.ask(run, search(WORD, limit="50"), case)
    for case, seen in found.items():
        quiet([seen], case)
    return found


async def test_a_failing_engine(leak: ApiLeakWorld) -> None:
    """For a caller who sees something, and for one of whose sources everything is hidden, against
    the same source when it held nothing."""
    alone = EVERYONE.over(leak.disabled)
    before = await engine_failures(leak, EVERYONE, {})
    empty = await engine_failures(leak, alone, {})
    assert {seen.answer.status for case, seen in before.items() if case.startswith("open")} == {503}
    await add_target(leak)
    marks = await leak.marks()
    assert await engine_failures(leak, EVERYONE, marks) == before
    assert await engine_failures(leak, alone, marks) == empty
    assert len(before) == 5 * len(FAILURES)


def failure(kind: type[Exception]) -> Exception:
    """An error of ``kind`` that holds the canary, also where the store's own text is fixed."""
    made = kind()
    made.args = (MARK,)
    return made


STORE = (ContentStoreUnavailable, BlobNotFound, ContentIntegrityError, RuntimeError)


async def test_a_failing_store(leak: ApiLeakWorld, app: App) -> None:
    """A hidden item is the 404 while the store fails: only an item that may be seen meets it."""
    planned = leak.planned()[0]
    asked = questions(leak, planned)

    async def failures(marks: Any) -> dict[str, list[Seen]]:
        found = {}
        with every_log() as log:
            watch = Watch(app.surface, log)
            watch.marks = marks
            for kind in STORE:
                name = kind.__name__
                app.store.failure = failure(kind)
                found[name] = await watch.all(EVERYONE, asked, name)
                quiet(found[name], name)
        app.store.failure = None
        return found

    before = await failures({})
    for answers in before.values():
        assert [missing(seen) for seen in answers] == [False] * 4 + [True] * 3
    target = await add_target(leak)
    groups(app, ALICE, EXTRA)
    shown = await failures({})
    assert not any(missing(seen) for answers in shown.values() for seen in answers)
    groups(app, ALICE)
    assert target.asset == planned
    after = await failures(await leak.marks())
    for name, answers in before.items():
        alike(answers, after[name], asked)


Fails = Callable[[int, str], bool]


def failing(url: str, fails: Fails) -> tuple[ConnectionFactory, list[int]]:
    """Connections on which the statements that ``fails`` names, by number and text, fail; and the
    number of statements that were sent. Number 0 is the connection itself."""
    sent = [0]

    class Cursor(psycopg.AsyncCursor[Any]):
        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            sent[0] += 1
            if fails(sent[0], query_text(query).decode()):
                raise psycopg.OperationalError(MARK)
            return await super().execute(query, *args, **kwargs)

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        if fails(0, ""):
            raise psycopg.OperationalError(MARK)
        async with await psycopg.AsyncConnection.connect(
            url, autocommit=True, cursor_factory=Cursor
        ) as conn:
            yield conn

    return connect, sent


TABLES = (
    "sources",
    "assets",
    "collections",
    "permission_evidence",
    "asset_revisions",
    "coverage_sources",
    "coverage_items",
    "relationships",
    "relationship_evidence",
    "code_index_snapshots",
    "code_index_files",
)


# What the decision on the files of a repository reads: a search over an empty source reads it too.
DECISION = frozenset(
    {"assets", "collections", "permission_evidence", "asset_revisions", "code_index_files"}
)


def of_table(table: str) -> Fails:
    named_in = re.compile(rf"\b(FROM|JOIN)\s+{table}\b")
    return lambda _, text: named_in.search(text) is not None


async def test_one_failing_table(leak: ApiLeakWorld, app: App) -> None:
    """A search over a source that holds hidden repositories alone is the search over the same
    source when it was empty, whichever table fails: also those that only the decision on the
    files of a repository reads, :data:`DECISION` (M08-24)."""
    url, run = leak.both.world.connect.url, EVERYONE.over(leak.disabled)

    async def answers(watch: Watch) -> dict[str, Seen]:
        found = {}
        for table in TABLES:
            app.reads.configure(connections=failing(url, of_table(table))[0])
            found[table] = await watch.ask(run, search(WORD))
        return found

    with every_log() as log:
        watch = Watch(app.surface, log)
        no_match = (await watch.ask(run, search(WORD))).answer
        assert (no_match.status, json.loads(no_match.body)["results"]) == (200, [])
        empty = await answers(watch)
        await add_target(leak)
        watch.marks = await leak.marks()
        after = await answers(watch)
    assert after == empty
    for table in DECISION:
        answer = empty[table].answer
        assert (answer.status, answer.body) == (503, UNAVAILABLE_BODY), table
    for table, seen in after.items():
        quiet([seen], table)


async def test_a_failing_database(leak: ApiLeakWorld, app: App) -> None:
    """All of it, each table alone, and each statement in turn. Some failures are a 503; where a
    permission is decided, what could not be decided is not shown. It is the same with the hidden
    part and without."""
    url = leak.both.world.connect.url
    alone = EVERYONE.over(leak.disabled)

    async def broken(watch: Watch, run: Run, question: Question) -> list[Seen]:
        """The connection, then each table."""
        rules: list[Fails] = [lambda number, _: number == 0, *map(of_table, TABLES)]
        answers = []
        for rule in rules:
            app.reads.configure(connections=failing(url, rule)[0])
            answers.append(await watch.ask(run, question))
        return answers

    async def in_turn(watch: Watch, run: Run, question: Question) -> list[Seen]:
        answers: list[Seen] = []
        for at in range(200):
            connect, sent = failing(url, lambda number, _, at=at: number == at)  # type: ignore[misc]
            app.reads.configure(connections=connect)
            answers.append(await watch.ask(run, question, f"statement {at}"))
            if at > sent[0]:  # it was not reached: the answer without a failure
                break
        assert len(answers) > 5
        return answers

    whole_search, _, around, _, *itself = questions(leak, leak.planned()[0])
    asked = [(EVERYONE, question) for question in (whole_search, around, *itself)]
    asked.append((alone, whole_search))
    with every_log() as log:
        watch = Watch(app.surface, log)
        before = [(await broken(watch, *one), await in_turn(watch, *one)) for one in asked]
        await add_target(leak)
        watch.marks = await leak.marks()
        for (run, question), (whole, stepwise) in zip(asked, before, strict=True):
            assert whole[0].answer.status == 503
            after = await broken(watch, run, question)
            alike(whole[:1], after[:1], [question])
            assert [seen.answer for seen in after] == [seen.answer for seen in whole], question
            # KNOWN LIMIT (amendment to M10-6): with the hidden part there are more statements, so
            # more places to fail at, and ``related`` of a hidden item can be the 503 where that
            # of a missing one is the 404 already. Each is an answer that is there without it too.
            later = await in_turn(watch, run, question)
            alike(stepwise[-1:], later[-1:], [question])
            assert {s.answer for s in later} == {s.answer for s in stepwise}, question
            if question.item == leak.hidden[0].asset:
                assert {s.answer.body for s in later} == {NOT_FOUND_BODY, UNAVAILABLE_BODY}
            quiet([*whole, *stepwise, *after, *later], str(question))
