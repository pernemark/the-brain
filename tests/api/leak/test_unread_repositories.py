"""A failure never tells that a hidden repository is indexed (M08-24 criteria 1 and 5). Real
PostgreSQL; both engines are scripted, so that each can fail in every way. SYNTHETIC DATA ONLY.

Zoekt is asked only about repositories the caller may read, so without one it gets no request, and
how it fails changes nothing. Before that, every code search reads the manifests and the facts of
the files, over nothing too, so a table that cannot be read gives one answer whatever is indexed.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from brain.permissions.decision_cache import DecisionCache
from brain.search.code_search import search_code
from brain.search.combined_search import search as search_both
from tests.api.leak.oracle import Seen, Watch, every_log
from tests.api.leak.surface import HttpSurface, Run, search
from tests.api.leak.test_failures import failing, of_table
from tests.api.run_support import UNAVAILABLE_BODY
from tests.api.search_support import SearchWorld, search_world
from tests.permissions.leak.harness import serialise
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.leak.test_unasked import NO_LIST
from tests.search.selection_support import SELECTION, kind, repository
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

QUERY = search("needle", limit="50")


async def indexed(world: SearchWorld, source: UUID, repo: int, **files: str) -> None:
    """A repository with a manifest, each file granted to one principal, which Zoekt serves."""
    for path, principal in files.items():
        await world.code.add(source, repo, path.encode(), b"needle\n", principals=(principal,))
    await world.code.mirror(source, repo, {path.encode(): b"needle\n" for path in files})
    await world.code.run(source, c.scripted())
    name, snapshot = c.repository_name(source, repo), await world.code.newest(source, repo)
    assert snapshot is not None
    world.listed[name] = snapshot
    world.matches += [c.file_match(name, snapshot, path) for path in files]


async def test_zoekt_is_not_asked_when_nothing_may_be_read() -> None:
    """For a caller who may read an issue of the source and none of its repositories, every way
    to search is what it was when nothing was indexed, however Zoekt fails."""
    async with search_world() as world:
        source = await world.source()
        issue = await world.page(source, "issue/1")
        subject, scope = q.alice(), q.scope(q.alice(), source)
        engines = world.engines

        async def answers() -> dict[str, tuple[str, str, Seen]]:
            found = {}
            with every_log() as log:
                watch = Watch(HttpSurface(world.reads), log)
                for case, answer in NO_LIST.items():
                    world.files.inner = httpx.MockTransport(lambda _, answer=answer: answer())
                    values: dict[str, Any] = {"limit": 50, "freshness": q.DAY}
                    async with world.world.connect() as conn:
                        both = await search_both(
                            conn,
                            subject,
                            scope,
                            "needle",
                            documents=engines.documents,
                            alias=engines.alias,
                            embedder=None,
                            code=engines.code,
                            cache=DecisionCache(300),
                            **values,
                        )
                        code = await search_code(
                            conn, subject, scope, "needle", client=engines.code, **values
                        )
                    seen = await watch.ask(Run("alice"), QUERY, case)
                    found[case] = serialise(both), serialise(code), seen
            return found

        before = await answers()
        await indexed(world, source, 1, a=BOB, b=BOB)
        assert len(await world.code.rows("SELECT 1 FROM code_index_files")) == 2
        assert await answers() == before
        assert world.files.exchanges == []
        for _, code, seen in before.values():
            assert (seen.answer.status, str(issue.asset) in seen.answer.text) == (200, True)
            assert code == serialise(await world.code.find("needle", await world.source()))


TABLES = (
    "permission_evidence",
    "code_index_files",
    "code_index_snapshots",
    "assets",
    "asset_revisions",
    "collections",
)


async def test_a_table_that_cannot_be_read_is_one_answer_whatever_is_indexed() -> None:
    """Its statement fails, or another connection holds the table for longer than the run's bound:
    the fixed 503 for a source that holds nothing, one with a repository that is wholly hidden,
    one with a repository hidden in part, and one with a readable repository."""
    async with search_world(api_run_timeout_seconds=1) as world:
        empty, hidden, part, mine = [await world.source() for _ in range(4)]
        await indexed(world, hidden, 1, a=BOB, b=BOB)
        await indexed(world, part, 1, a=ALICE, b=BOB)
        await indexed(world, mine, 1, a=ALICE, b=ALICE)
        runs = [Run("alice").over(source) for source in (empty, hidden, part, mine)]
        surface, url = HttpSurface(world.reads), world.world.connect.url
        connections = world.factory

        async def answers() -> list[Any]:
            """One after the other: each has the whole bound, also on a busy machine."""
            return [await surface.ask(run, QUERY) for run in runs]

        before = await answers()
        assert [answer.status for answer in before] == [200] * 4
        assert before[0] == before[1] == before[2]
        assert before[3].text.count('"asset"') == 2
        world.files.exchanges.clear()

        with every_log() as log:
            watch = Watch(surface, log)
            for table in TABLES:
                world.reads.configure(connections=failing(url, of_table(table))[0])
                first, *others = [await watch.ask(run, QUERY, table) for run in runs]
                assert (first.answer.status, first.answer.body) == (503, UNAVAILABLE_BODY), table
                assert others == [first] * 3, table
                assert first.lines != (), table
        world.reads.configure(connections=connections)

        for table in TABLES:
            async with await psycopg.AsyncConnection.connect(url) as holder:
                await holder.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE".encode())
                held = list(await asyncio.gather(*[surface.ask(run, QUERY) for run in runs]))
                await holder.rollback()
            assert (held[0].status, held[0].body) == (503, UNAVAILABLE_BODY), table
            assert held == [held[0]] * 4, table
        assert world.files.exchanges == []
        assert await answers() == before


async def test_each_statement_of_the_selection_failing_is_one_answer_whatever_is_indexed() -> None:
    """M08-26 criterion 5: with the first files, their set read, the manifests or the last set read
    failing alone, a source that holds nothing, one whose repositories are wholly hidden, one with
    repositories hidden in part, and one with readable repositories give the same bytes and the
    same log line. Each holds a small repository and one of which one file is asked about first."""
    files = 30
    everything = range(files + 1)
    async with search_world() as world:
        empty, hidden, part, mine = [await world.source() for _ in range(4)]
        for source, large, small in (
            (hidden, everything, {0, 1, 2}),
            (part, {5}, {1}),
            (mine, (), ()),
        ):
            await repository(world.code, source, 1, files, large)
            await repository(world.code, source, 2, 2, small)
        runs = [Run("alice").over(source) for source in (empty, hidden, part, mine)]
        connections, url = world.factory, world.world.connect.url
        reached: list[str] = []

        def nth(place: int) -> Any:
            """The statement at this place of the selection fails, in each request."""

            def fails(_: int, text: str) -> bool:
                found = kind(text)
                if found is None:
                    return False
                reached.append(found)
                return len(reached) == place + 1

            return fails

        with every_log() as log:
            watch = Watch(HttpSurface(world.reads), log)
            for place in range(len(SELECTION)):
                seen = []
                for run in runs:
                    reached.clear()
                    world.reads.configure(connections=failing(url, nth(place))[0])
                    seen.append(await watch.ask(run, QUERY, SELECTION[place]))
                    # It ends the search: no later statement is sent, and Zoekt is not asked.
                    assert reached == SELECTION[: place + 1]
                assert (seen[0].answer.status, seen[0].answer.body) == (503, UNAVAILABLE_BODY)
                assert seen == [seen[0]] * 4, SELECTION[place]
                assert seen[0].lines != (), SELECTION[place]
        assert world.files.exchanges == []
        world.reads.configure(connections=connections)
        for run in runs:
            assert (await HttpSurface(world.reads).ask(run, QUERY)).status == 200
