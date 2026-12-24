"""The one search while the code index is unavailable (M08-23): the documents come, and the answer
says that it may miss something. The numbers in the docstrings are the acceptance criteria of
``docs/work/M08-23.md``. Real PostgreSQL and OpenSearch, a scripted Zoekt. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.permissions import revision_facts
from brain.search import zoekt_client
from brain.search.combined_results import SearchHit, SearchResults
from brain.search.search_errors import (
    CodeIndexRejected,
    CodeIndexUnavailable,
    IndexRejected,
    IndexUnavailable,
)
from tests.search.code_bulk import change, delete
from tests.search.code_support import CodeWorld
from tests.search.combined_support import Both, ids, path_of
from tests.search.failing_zoekt import (
    MARK,
    PARTS,
    REJECTED,
    UNAVAILABLE,
    Fails,
    Part,
    never,
    refused,
)
from tests.search.support import BOB, World, lines
from tests.search.test_code_search_sets import Zoekt

pytestmark = pytest.mark.anyio

ERROR = CodeIndexUnavailable.__name__


@dataclass
class Half:
    """A wiki page and a repository. ``docs`` are the files that the document index holds too."""

    both: Both
    pages: UUID
    repo: UUID
    page: UUID
    files: dict[str, UUID]
    zoekt: Zoekt

    async def search(self, code: httpx.AsyncBaseTransport | None = None, **values: Any) -> Any:
        return await self.both.search(
            "needle", self.pages, self.repo, code=code or self.zoekt.tapped, **values
        )

    async def without(
        self, part: Part, failure: Any = refused, nth: int = 1, **values: Any
    ) -> tuple[SearchResults, list[Part]]:
        """The answer when Zoekt fails in ``part``, and what Zoekt was asked."""
        fails = Fails(self.zoekt.tapped, part, failure, nth)
        return await self.search(fails, **values), fails.asked


@pytest.fixture
async def half(world: World, code: CodeWorld) -> Both:
    """One catalog, the real document index, and no indexer for code."""
    code.connect = world.connect
    return Both(world, code)


async def made(both: Both, files: list[str], docs: tuple[str, ...] = ()) -> Half:
    pages, repo = await both.world.source(), await both.code.source()
    page = await both.world.add(pages, "p.md", lines("needle"))
    shard = await both.files(repo, 1, {name: f"needle {name}\n".encode() for name in files})
    for name in docs:
        await both.document(shard.assets[name], lines(f"needle {name}"))
    await both.index(pages, repo)
    for source in (pages, repo):
        await both.world.execute(
            "INSERT INTO coverage_sources (source_id, partial, finished_at) "
            "VALUES (%s, false, now())",
            source,
        )
    zoekt = Zoekt({shard.name: (shard.snapshot, files)})
    return Half(both, pages, repo, page, shard.assets, zoekt)


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    """The client's own deadline, for a Zoekt that never answers."""
    monkeypatch.setattr(zoekt_client, "QUERY_TIMEOUT", 0.2)
    monkeypatch.setattr(zoekt_client, "_TRANSFER_TIMEOUT", 0.1)


def warned(caplog: pytest.LogCaptureFixture) -> list[Any]:
    """The fields of each warning of the platform since the last call."""
    found = [
        record.__dict__.get("fields")
        for record in caplog.records
        if record.name.startswith("brain") and record.levelno >= logging.WARNING
    ]
    caplog.clear()
    return found


@pytest.mark.parametrize("part", PARTS)
async def test_the_documents_come_without_the_code_index(
    half: Both, short: None, caplog: pytest.LogCaptureFixture, part: Part
) -> None:
    """1 and 7: whichever way it is unavailable, and one warning in the log for each search."""
    world = await made(half, ["code.py"])
    warned(caplog)
    whole = await world.search()
    assert set(ids(whole)) == {world.page, world.files["code.py"]}
    assert (whole.partial, whole.more, warned(caplog)) == (False, False, [])
    page = next(hit for hit in whole.hits if hit.facts.asset.id == world.page)
    for name, failure in UNAVAILABLE.items():
        found, asked = await world.without(part, failure)
        assert found.hits == (page,), name
        assert (found.partial, found.more) == (True, False), name
        assert asked == list(PARTS[: PARTS.index(part) + 1]), name
        assert warned(caplog) == [{"error": ERROR}], name


def _after(whole: SearchResults, code: set[UUID], docs: set[UUID], nth: int) -> list[SearchHit]:
    """The hits when the ``nth`` request for lines fails, in the order of the whole answer."""
    kept, seen = [], 0
    for hit in whole.hits:
        asset = hit.facts.asset.id
        seen += asset in code
        if asset not in code or seen < nth:
            kept.append(hit)
        elif asset in docs:
            kept.append(SearchHit(hit.facts, hit.pieces[1:]))
    return kept


async def test_what_has_its_lines_stays_and_no_more_are_asked_for(
    half: Both, caplog: pytest.LogCaptureFixture
) -> None:
    """2."""
    files = ["a.py", "b.py", "c.py", "d.py", "e.py"]
    docs = ("b.py", "d.py")
    world = await made(half, files, docs)
    whole = await world.search()
    code, held = set(world.files.values()), {world.files[name] for name in docs}
    assert len(whole.hits) == 6
    for hit in whole.hits:
        both = hit.facts.asset.id in held
        assert len(hit.pieces) == 1 + both, path_of(hit)
    warned(caplog)
    for nth in range(1, len(files) + 1):
        expected = _after(whole, code, held, nth)
        found, asked = await world.without("lines", nth=nth)
        assert (list(found.hits), found.partial, found.more) == (expected, True, False), nth
        assert asked == ["list", "candidates", *["lines"] * nth]
        assert warned(caplog) == [{"error": ERROR}], nth
    # The case of the criterion: the first gives its lines, one that both found keeps its
    # passages, and one that only the code index has is left out.
    kinds = [(hit.facts.asset.id in code, len(hit.pieces)) for hit in _after(whole, code, held, 2)]
    assert sorted(kinds) == [(False, 1), (True, 1), (True, 2)]
    for limit in (1, 2, 3):
        expected = _after(whole, code, held, 1)
        found, asked = await world.without("lines", limit=limit)
        assert list(found.hits) == expected[:limit], limit
        assert (found.partial, found.more) == (True, len(expected) > limit), limit
        assert asked.count("lines") == 1
    # Lines nobody needs are not asked for, so nothing failed.
    warned(caplog)
    found, _ = await world.without("lines", nth=3, limit=1)
    assert (found.hits, found.more, found.partial) == (whole.hits[:1], True, False)
    assert warned(caplog) == []


async def hidden(world: Half) -> None:
    await world.both.world.grant(world.page, (BOB,), age=timedelta())


async def nothing(world: Half) -> None:
    """The page is not changed."""


async def edited(world: Half) -> None:
    await change(world.both.code, [world.page], b"other text\n")


async def removed(world: Half) -> None:
    await delete(world.both.code, [world.page])


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("act", [hidden, edited, removed, nothing])
async def test_without_any_result_it_is_the_error(
    half: Both,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    part: Part,
    act: Callable[[Half], Awaitable[None]],
) -> None:
    """3: the only document is hidden, changed since it was verified, or cannot be cited."""
    world = await made(half, ["code.py"])
    assert (await world.without(part))[0].hits != ()
    asking: dict[str, Any] = {}
    if act is nothing:
        asking["usable"] = lambda facts: facts.asset.id != world.page
    elif act is hidden:
        await act(world)
    else:
        read = revision_facts.current

        async def changed(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(revision_facts, "current", read)  # once
            await act(world)
            return await read(*args, **kwargs)

        monkeypatch.setattr(revision_facts, "current", changed)
    warned(caplog)
    with pytest.raises(CodeIndexUnavailable) as caught:
        await world.without(part, asking=asking)
    assert str(caught.value) == CodeIndexUnavailable.text
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)
    assert warned(caplog) == []  # who asked logs the error
    # With Zoekt running it is an answer, also without the page.
    assert ids(await world.search(asking=asking)) == [world.files["code.py"]]


async def test_a_wrong_answer_and_a_failing_document_index_stay_errors(half: Both) -> None:
    """4, with documents that match."""
    world = await made(half, ["code.py"], ("code.py",))
    for part in PARTS:
        for name, failure in REJECTED.items():
            with pytest.raises(CodeIndexRejected) as caught:
                await world.without(part, failure)
            assert caught.value.__context__ is None, name
    errors = {500: IndexUnavailable, 400: IndexRejected}
    for status, error in errors.items():
        node = httpx.MockTransport(lambda _, status=status: httpx.Response(status, json={}))
        with pytest.raises(error):
            await world.search(documents=node)
        with pytest.raises(error):  # the first of the two is told
            await world.without("list", documents=node)


def ends_in(seconds: float) -> dict[str, float]:
    return {"code_until": asyncio.get_running_loop().time() + seconds}


@pytest.mark.parametrize("part", PARTS)
async def test_the_time_of_the_code_part_is_the_callers(half: Both, part: Part) -> None:
    """5: a Zoekt that never answers costs what the caller gives, for all three parts together."""
    world = await made(half, ["code.py"])
    async with asyncio.timeout(10):  # the client's own deadline is 15 s
        found, asked = await world.without(part, never, asking=ends_in(1))
    assert (ids(found), found.partial) == ([world.page], True)
    assert asked[-1] == part


async def test_no_request_once_the_time_is_over(
    half: Both, caplog: pytest.LogCaptureFixture
) -> None:
    """Amendment 2."""
    world = await made(half, ["code.py"])
    warned(caplog)
    fails = Fails(world.zoekt.tapped, "list", refused)
    found = await world.search(fails, asking=ends_in(-1))
    assert (ids(found), found.partial, fails.asked) == ([world.page], True, [])
    assert warned(caplog) == [{"error": ERROR}]
    # Nothing to ask for is nothing that failed.
    await half.world.grant(world.files["code.py"], (BOB,), age=timedelta())
    found = await world.search(fails, asking=ends_in(-1))
    assert (ids(found), found.partial, fails.asked) == ([world.page], False, [])
    assert warned(caplog) == []


async def test_the_clients_own_deadline_stays(half: Both, short: None) -> None:
    """5: it ends a request before a later time of the caller, and without one."""
    world = await made(half, ["code.py"])
    async with asyncio.timeout(10):
        for asking in ({}, {"code_until": None}, ends_in(3600)):
            found, _ = await world.without("candidates", never, asking=asking)
            assert (ids(found), found.partial) == ([world.page], True)


@pytest.mark.parametrize("listens", [True, False])
async def test_over_a_real_connection(half: Both, listens: bool) -> None:
    """1 and 5 without a scripted transport: a port that nobody serves, and one that takes the
    connection and never answers."""
    world = await made(half, ["code.py"])
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        if listens:
            port.listen()
        address = f"http://127.0.0.1:{port.getsockname()[1]}"
        async with asyncio.timeout(10):
            found = await half.search(
                "needle", world.pages, world.repo, asking=ends_in(1), zoekt_url=address
            )
    assert (ids(found), found.partial) == ([world.page], True)


@pytest.mark.parametrize("part", PARTS)
async def test_a_cancelled_search_stays_cancelled(half: Both, part: Part) -> None:
    """5."""
    world = await made(half, ["code.py"])
    fails = Fails(world.zoekt.tapped, part, never)
    task = asyncio.create_task(world.search(fails, asking=ends_in(60)))
    async with asyncio.timeout(20):
        while part not in fails.asked:
            await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.wait([task], timeout=10)
    assert task.cancelled()


async def test_nothing_of_the_content_is_logged(
    half: Both, caplog: pytest.LogCaptureFixture
) -> None:
    """7: not the query, a path, a text or what Zoekt said, at ``DEBUG``."""
    pages, repo = await half.world.source(), await half.code.source()
    await half.world.add(pages, f"{MARK}.md", lines(MARK), title=MARK)
    shard = await half.files(repo, 1, {f"{MARK}.py": MARK.encode()})
    await half.index(pages)
    zoekt = Zoekt({shard.name: (shard.snapshot, [f"{MARK}.py"])})
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    shown = []
    for part in PARTS:
        for failure in (refused, UNAVAILABLE["503"], *REJECTED.values()):
            fails = Fails(zoekt.tapped, part, failure)
            try:
                shown.append(repr(await half.search(MARK, pages, repo, code=fails)))
            except CodeIndexRejected as error:
                shown.append(repr(error) + str(error))
    found = shown.count("<SearchResults n=1>")
    assert (found, len(shown)) == (2 * len(PARTS), 5 * len(PARTS))
    ours = [r for r in caplog.records if r.name.startswith("brain")]
    assert len(ours) == found
    assert MARK not in " ".join(shown + [r.getMessage() + str(r.__dict__) for r in ours])
