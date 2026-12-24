"""A hidden document never causes an error, and an error tells nothing (M08-7 criterion 10); nor
does an answer without the code index (M08-23).
SYNTHETIC DATA ONLY. The engines are the real ones; only the answer named is changed.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from brain.search.combined_results import SearchResults
from brain.search.opensearch_client import MAX_RESPONSE_BYTES
from brain.search.search_errors import (
    CodeIndexRejected,
    CodeIndexUnavailable,
    IndexRejected,
    IndexUnavailable,
    SearchError,
)
from tests.search import query_support as q
from tests.search.combined_support import Both, Changed
from tests.search.leak.canaries import WORD, canary, everything, leaks
from tests.search.leak.oracle import Function, ask
from tests.search.leak.world import EMBEDDER, evidence, file, note, page
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio

FUNCTIONS: tuple[Function, ...] = ("search", "documents")
MARK = canary("engine")


class Failing(httpx.AsyncBaseTransport):
    """The real transport, except that requests to ``path`` get ``failure``."""

    def __init__(self, path: str, failure: Callable[[], httpx.Response]) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.path = path
        self.failure = failure
        self.failed = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(self.path):
            self.failed += 1
            return self.failure()
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def refused() -> httpx.Response:
    raise httpx.ConnectError(MARK)


def timed_out() -> httpx.Response:
    raise httpx.ReadTimeout(MARK)


FAILURES: dict[str, tuple[Callable[[], httpx.Response], bool]] = {
    # The answer or its absence, and whether the engine counts as unavailable.
    "refused": (refused, True),
    "time-out": (timed_out, True),
    "5xx": (lambda: httpx.Response(503, text=MARK), True),
    "4xx": (lambda: httpx.Response(400, json={"error": {"reason": MARK}}), False),
    "malformed": (lambda: httpx.Response(200, text=f'{{"hits": "{MARK}'), False),
    "wrong shape": (lambda: httpx.Response(200, json=[MARK]), False),
    "oversized": (
        lambda: httpx.Response(200, content=MARK.encode() * (MAX_RESPONSE_BYTES // len(MARK) + 1)),
        False,
    ),
}
ENGINES: dict[str, tuple[tuple[str, ...], tuple[type[SearchError], type[SearchError]]]] = {
    "opensearch": (("/_mapping", "/_search", "/_mget"), (IndexUnavailable, IndexRejected)),
    "zoekt": (("/api/list", "/api/search"), (CodeIndexUnavailable, CodeIndexRejected)),
}


async def test_a_failure_is_the_same_with_and_without_hidden_items(
    both: Both, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure is the error, but for a Zoekt that is unavailable: then it is the documents that
    were found, with ``partial`` and one line in the log (M08-23). Each is the same with the hidden
    part and without."""
    pages, repo = await both.world.source(), await both.code.source()
    for source in (pages, repo):
        await note(both, source)
    shown = {await page(both, pages, "mine", WORD)}
    held, mine = await file(both, repo, 101, "mine.txt", WORD)
    shown.add(held)  # the document index has it too
    await both.index(pages, repo)
    await both.serve(mine)
    caplog.set_level(logging.DEBUG)

    def ours() -> list[logging.LogRecord]:
        return [record for record in caplog.records if record.name.startswith("brain")]

    async def failures() -> dict[str, tuple[object, ...]]:
        found: dict[str, tuple[object, ...]] = {}
        for engine, (paths, errors) in ENGINES.items():
            for path in paths:
                for name, (failure, unavailable) in FAILURES.items():
                    case = f"{engine}, {path}, {name}"
                    transport = Failing(path, failure)
                    logged = len(ours())
                    if engine == "zoekt" and unavailable:
                        asked = await ask(both, "search", pages, repo, zoekt=transport)
                        assert transport.failed == 1, case
                        assert isinstance(asked.value, SearchResults), case
                        assert (set(asked.ids), asked.value.partial) == (shown, True), case
                        assert leaks(repr(asked.value) + everything(asked.value), [MARK]) == []
                        (line,) = ours()[logged:]
                        told = (
                            line.name,
                            line.levelname,
                            line.getMessage(),
                            repr(vars(line)["fields"]),
                        )
                        found[case] = asked.value, everything(asked.value), told
                        continue
                    with pytest.raises(SearchError) as caught:
                        await ask(both, "search", pages, repo, **{engine: transport})  # type: ignore[arg-type]
                    error = caught.value
                    assert transport.failed == 1, case
                    assert type(error) is errors[0 if unavailable else 1], case
                    assert (str(error), error.args) == (error.text, (error.text,)), case
                    assert error.__cause__ is None, case
                    assert error.__context__ is None, case
                    assert ours()[logged:] == [], case
                    found[case] = type(error), repr(error)
        return found

    without = await failures()
    hidden_mark = canary("hidden")
    hidden = [await page(both, pages, f"{hidden_mark}/{WORD}", f"{WORD} {WORD}", title=WORD)]
    asset, theirs = await file(both, repo, 201, f"{hidden_mark}/{WORD}", WORD)
    hidden.append(asset)
    await both.index(pages, repo)
    await both.serve(mine, theirs)
    assert set(hidden) <= set((await ask(both, "search", pages, repo)).ids)
    await evidence(both, hidden, BOB)
    caplog.clear()
    after = await failures()
    assert after == without
    assert len(without) == 5 * len(FAILURES)
    assert leaks(repr(after), [hidden_mark], hidden) == []
    logged = caplog.text + " ".join(str(record.__dict__) for record in caplog.records)
    # The records of the HTTP library hold what the transport raised here in its place: ours do
    # not, and nobody's hold a hidden item.
    assert leaks(" ".join(str(r.__dict__) for r in ours()), [MARK]) == []
    assert leaks(logged, [hidden_mark], hidden) == []


def _without(field: str) -> Callable[[dict[str, Any]], object]:
    return lambda hit: {**hit, "_source": {k: v for k, v in hit["_source"].items() if k != field}}


def _with(field: str, value: object) -> Callable[[dict[str, Any]], object]:
    return lambda hit: {**hit, "_source": {**hit["_source"], field: value}}


BROKEN: dict[str, Callable[[dict[str, Any]], object]] = {
    "no asset": _without("asset_id"),
    "no revision": _without("revision_id"),
    "no chunk": _without("chunk"),
    "one more field": _with("title", MARK),
    "asset of another type": _with("asset_id", 7),
    "asset that is no id": _with("asset_id", MARK),
    "revision of another type": _with("revision_id", [MARK]),
    "chunk of another type": _with("chunk", MARK),
    "chunk out of range": _with("chunk", -1),
    "no source": lambda hit: {"_id": hit["_id"]},
    "no object": lambda _: MARK,
}


async def test_a_broken_hidden_document_changes_nothing(both: Both) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    for source in (pages, repo):
        await note(both, source)
    await page(both, pages, "mine", WORD)
    _, mine = await file(both, repo, 101, "mine.txt", WORD)
    await both.index(pages, repo, embedder=EMBEDDER)
    await both.serve(mine)
    before = {function: await ask(both, function, pages, repo) for function in FUNCTIONS}
    hidden = await page(both, pages, WORD, f"{WORD} {WORD}", title=WORD)
    await both.index(pages, embedder=EMBEDDER)
    await evidence(both, [hidden], BOB)

    changed = 0

    def broken(change: Callable[[dict[str, Any]], object]) -> Changed:
        def answer(request: httpx.Request, given: Any) -> Any:
            nonlocal changed
            if not request.url.path.endswith("/_search"):
                return given
            hits = given["hits"]["hits"]
            for place, hit in enumerate(hits):
                if hit["_source"]["asset_id"] == str(hidden):
                    hits[place] = change(hit)
                    changed += 1
            return given

        return Changed(answer)

    for function, first in before.items():
        for name, change in BROKEN.items():
            changed = 0
            asked = await ask(both, function, pages, repo, opensearch=broken(change))
            assert changed == 2, name  # in both lists
            assert asked.value == first.value, f"{function}, {name}"
            assert everything(asked.value) == everything(first.value), f"{function}, {name}"

    # An anchor that does not parse is an error for who may see the document, and nothing else.
    documents = await both.world.documents()
    document = {**documents[f"{hidden}:0"], "anchors": [MARK]}
    await q.put(both.world, await both.world.index(), {f"{hidden}:0": document})
    for function, first in before.items():
        asked = await ask(both, function, pages, repo)
        assert hidden in asked.offered()
        assert asked.value == first.value, function
    await evidence(both, [hidden], ALICE)
    with pytest.raises(IndexRejected) as caught:
        await ask(both, "search", pages, repo)
    assert MARK not in repr(caught.value) + str(caught.value)
    assert caught.value.__context__ is None


async def test_a_broken_hidden_file_changes_nothing(both: Both) -> None:
    """Zoekt is not asked about a repository with a hidden file, so what it says of one unasked
    is not used, whatever its form allows."""
    repo = await both.code.source()
    await note(both, repo)
    _, mine = await file(both, repo, 101, "mine.txt", WORD)
    asset, theirs = await file(both, repo, 201, WORD, WORD)
    await both.index(repo)
    await both.serve(mine, theirs)
    await evidence(both, [asset], BOB)
    asking: tuple[Function, ...] = ("search", "code")
    before = {function: await ask(both, function, repo) for function in asking}
    assert [len(asked.ids) for asked in before.values()] == [1, 1]

    def offers(name: str, version: str) -> Changed:
        def answer(request: httpx.Request, given: Any) -> Any:
            sent = json.loads(request.content)
            if request.url.path == "/api/search" and "ChunkMatches" not in sent["Opts"]:
                files = given["Result"]["Files"]
                offered = {"Repository": name, "Version": version, "FileName": WORD}
                files.insert(0, {**files[0], **offered})
            return given

        return Changed(answer)

    snapshots: list[tuple[str, str]] = [
        (theirs.name, theirs.snapshot),
        (theirs.name, "0" * 64),
        (mine.name, theirs.snapshot),
        (MARK, MARK),
    ]
    for function, first in before.items():
        for name, version in snapshots:
            asked = await ask(both, function, repo, zoekt=offers(name, version))
            assert name in asked.code_offered()
            assert asked.value == first.value, function
            assert not any(theirs.name in query for query in asked.line_queries())
