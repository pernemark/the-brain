"""``GET /search`` through ``create_app`` on real PostgreSQL with scripted engines
(``docs/work/M10-3.md``). The numbers in the docstrings are its acceptance criteria. Synthetic data
only.
"""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from brain.api.run_identity import ConnectionFactory
from brain.api.snapshot import Connection
from brain.permissions import revision_facts
from brain.search import code_search, combined_search
from tests.api.loop_clock import LoopClock
from tests.api.read_support import INVALID_REQUEST_BODY, query_text
from tests.api.run_support import UNAVAILABLE_BODY, new_service, raw
from tests.api.search_support import (
    SEARCH,
    SearchWorld,
    assets_of,
    names,
    search_world,
)
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.combined_support import line_requests
from tests.search.failing_zoekt import (
    MARK,
    PARTS,
    REJECTED,
    UNAVAILABLE,
    Fails,
    Failure,
    Part,
    never,
    refused,
)
from tests.search.support import ALICE, BOB

pytestmark = pytest.mark.anyio


@pytest.fixture
async def w() -> AsyncIterator[SearchWorld]:
    async with search_world() as made:
        yield made


# ---- 1: parameters ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?query=",
        "?query=%20%20",
        f"?query={'q' * 513}",
        "?query=a%00b",
        *(f"?query=needle&limit={v}" for v in ("0", "51", "01", "%2B1", "%D9%A1", "")),
        "?query=needle&query=needle",
        "?query=needle&limit=1&limit=1",
        *(f"?query=needle&{n}=x" for n in ("source", "sources", "filters", "offset")),
    ],
)
async def test_a_refused_request_borrows_nothing_and_asks_nothing(
    w: SearchWorld, query: str
) -> None:
    """1."""
    response = await w.reads.get(SEARCH + query, w.reads.token("user", "alice"))
    assert (response.status_code, response.content) == (400, INVALID_REQUEST_BODY)
    assert response.headers["Cache-Control"] == "no-store"
    assert w.factory.borrowed == 0
    assert w.reads.authenticator.calls == 0
    assert not w.requests


async def test_the_default_limit_is_ten_and_fifty_is_the_most(w: SearchWorld) -> None:
    """1."""
    source = await w.source()
    made = [await w.page(source, f"p{number:02d}.md") for number in range(12)]
    body = await w.answer()
    assert (assets_of(body), body["more"]) == (names(made[:10]), True)
    one = await w.answer(limit="1")
    assert (assets_of(one), one["more"]) == (names(made[:1]), True)
    every = await w.answer(limit="50")
    assert (assets_of(every), every["more"]) == (names(made), False)


async def test_the_text_reaches_the_engines_as_sent(
    w: SearchWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1: the node's query string is the text; the code search gets the same."""
    text = ' a&b +c "d" * AND ümlaut 漢字 '
    seen: list[str] = []
    real = code_search.code_candidates

    async def spy(conn: Any, subject: Any, scope: Any, sent: str, **values: Any) -> Any:
        seen.append(sent)
        return await real(conn, subject, scope, sent, **values)

    monkeypatch.setattr(combined_search, "code_candidates", spy)
    await w.page(await w.source(), "p.md")
    await w.answer(text)
    (sent,) = w.documents.searches
    should = sent.request["query"]["bool"]["should"]
    assert should[1]["multi_match"]["query"] == text
    assert seen == [text]


# ---- 3: the answer ------------------------------------------------------------------------------


def expected(item: Any, path: str, title: str | None, link: str, anchor: Any, content: Any) -> Any:
    return {
        "asset": str(item.asset),
        "source": str(item.source),
        "path": path,
        "title": title,
        "citation": {
            "link": link,
            "revision": item.source_revision,
            "revision_id": str(item.revision),
            "captured_at": "2026-01-02T03:04:05.000006Z",
            "anchor": anchor,
        },
        "warnings": [],
        "content": content,
    }


async def test_the_golden_body(w: SearchWorld) -> None:
    """3: a passage, code lines and a path-only match, in the order of the search, the exact
    keys, and the same bytes again."""
    pages, repo = await w.source(), await w.source()
    page = await w.page(pages, "page.md", title="A page", chunk=1)
    files = await w.repository(
        repo,
        {"code.py": b"first\nneedle code\n", "needle.bin": b"other\n"},
        code=c.chunk(b"needle code\n", line=2),
        needle=c.chunk(b"needle.bin", by_name=True),
    )
    links = {
        str(path).removeprefix("acme/widgets/"): str(link)
        for path, link in await w.world.rows(
            "SELECT path, canonical_url FROM assets WHERE source_id = %s", repo
        )
    }
    first = await w.search()
    again = await w.search()
    assert raw(first)[2] == raw(again)[2]
    assert first.headers["Cache-Control"] == "no-store"
    results = [
        expected(
            page, "page.md", "A page", f"https://example.test/{page.asset}", "lines=2", "text of 1"
        ),
        expected(
            files["code.py"],
            "acme/widgets/code.py",
            "code.py",
            links["code.py"],
            "lines=2",
            "needle code",
        ),
        expected(
            files["needle.bin"],
            "acme/widgets/needle.bin",
            "needle.bin",
            links["needle.bin"],
            None,
            None,
        ),
    ]
    order = assets_of(first.json())
    by_asset = {result["asset"]: result for result in results}
    golden = {
        "format": 1,
        "warnings": [],
        "evidence": "untrusted",
        "results": [by_asset[asset] for asset in order],
        "more": False,
    }
    assert first.content == json.dumps(golden, separators=(",", ":"), ensure_ascii=False).encode()
    async with w.world.connect() as conn:
        subject = q.alice()
        found = await combined_search.search(
            conn,
            subject,
            q.scope(subject, pages, repo),
            "needle",
            limit=10,
            freshness=q.DAY,
            documents=w.engines.documents,
            alias=w.world.alias,
            embedder=None,
            code=w.engines.code,
        )
    assert order == [str(hit.facts.asset.id) for hit in found.hits]
    assert len(order) == 3


# ---- 4, 6: the scope and the warnings -----------------------------------------------------------


async def test_the_sources_header_is_the_filter(w: SearchWorld) -> None:
    """4: only the named source's hits, and the other source's id in no request to an engine."""
    one, two = await w.source(), await w.source()
    first = await w.page(one, "one.md")
    await w.page(two, "two.md")
    await w.repository(two, {"two.py": b"needle\n"})
    mine = (await w.repository(one, {"one.py": b"needle\n"}))["one.py"]
    w.documents.exchanges.clear()
    w.files.exchanges.clear()
    body = await w.answer(sources=str(one))
    assert sorted(assets_of(body)) == sorted(names([first, mine]))
    assert body["warnings"] == []
    assert w.documents.exchanges
    assert w.files.exchanges
    assert all(str(two).encode() not in done.sent for done in w.requests)


async def test_a_source_the_run_may_not_use_gives_one_body(w: SearchWorld) -> None:
    """4: missing, disabled and, for a service, outside the entitlement."""
    one, disabled = await w.source(), await w.source()
    await w.page(one, "one.md")
    await w.page(disabled, "disabled.md")
    await w.world.execute("UPDATE sources SET enabled = false WHERE id = %s", disabled)
    async with await psycopg.AsyncConnection.connect(w.world.connect.url, autocommit=True) as conn:
        await new_service(conn, "bot", [], principals=(ALICE,))
    bot = w.reads.token("service", "bot")
    bodies = {(await w.search(sources=str(wanted))).content for wanted in (disabled, uuid4())}
    assert len(bodies) == 1
    body = json.loads(bodies.pop())
    assert (body["results"], body["warnings"]) == ([], ["scope_incomplete"])
    service = await w.search(sources=str(one), token=bot)
    assert service.json()["results"] == []
    assert service.json()["warnings"] == ["scope_incomplete", "permission_unverified"]
    w.documents.exchanges.clear()
    w.files.exchanges.clear()
    empty = await w.search(sources="")
    assert (empty.status_code, empty.json()["results"]) == (200, [])
    assert not w.requests


async def test_a_partial_source_is_said_once_and_never_named(w: SearchWorld) -> None:
    """6."""
    whole, partial = await w.source(), await w.source(complete=False)
    page = await w.page(whole, "whole.md")
    assert (await w.answer())["warnings"] == ["scope_incomplete"]
    narrowed = await w.answer(sources=f"{whole},{partial},{uuid4()}")
    assert narrowed["warnings"] == ["scope_incomplete"]
    assert str(partial) not in json.dumps(narrowed)
    outside = await w.answer(sources=str(whole))
    assert (outside["warnings"], assets_of(outside)) == ([], names([page]))
    w.candidates.clear()
    w.node.keyword = q.found([])
    nothing = await w.answer()
    assert (nothing["results"], nothing["warnings"]) == ([], ["scope_incomplete"])
    await w.note(partial, None)
    assert (await w.answer())["warnings"] == ["scope_incomplete"]


async def test_stale_and_the_service_warning(w: SearchWorld) -> None:
    """6: ``stale`` on a hit with a newer revision at the source, ``permission_unverified`` for a
    service run only, never ``inferred``."""
    source = await w.source()
    old, fresh = await w.page(source, "old.md"), await w.page(source, "fresh.md")
    await w.world.execute(
        "INSERT INTO coverage_items (asset_id, source_id, state, updated_at) "
        "VALUES (%s, %s, 'stale', now())",
        old.asset,
        source,
    )
    async with await psycopg.AsyncConnection.connect(w.world.connect.url, autocommit=True) as conn:
        await new_service(conn, "bot", [source], principals=(ALICE,))
    user = await w.answer()
    assert user["warnings"] == []
    assert {r["asset"]: r["warnings"] for r in user["results"]} == {
        str(old.asset): ["stale"],
        str(fresh.asset): [],
    }
    service = await w.search(token=w.reads.token("service", "bot"))
    assert service.json()["warnings"] == ["permission_unverified"]
    assert "inferred" not in service.text


# ---- 5: only citable hits count -----------------------------------------------------------------


async def test_the_limit_counts_only_hits_that_can_be_cited(w: SearchWorld) -> None:
    """5."""
    repo = await w.source()
    files = await w.repository(
        repo, {f"{n}.py": b"needle\n" for n in ("a1", "a2", "a3", "b1", "b2", "b3")}
    )
    for name in ("a1.py", "a2.py", "a3.py"):
        await w.unlink(files[name].asset)
    body = await w.answer(limit="2")
    assert (assets_of(body), body["more"]) == (names([files["b1.py"], files["b2.py"]]), True)
    asked = "".join(line_requests(w.files))
    assert "Ab1" in asked
    assert not any(f"A{name}" in asked for name in ("a1", "a2", "a3"))
    await w.unlink(files["b3.py"].asset)
    two = await w.answer(limit="2")
    assert (assets_of(two), two["more"]) == (assets_of(body), False)


async def test_documents_without_a_link_do_not_use_up_the_limit(w: SearchWorld) -> None:
    """5."""
    source = await w.source()
    for number in range(3):
        await w.page(source, f"hidden{number}.md", linked=False)
    made = [await w.page(source, f"shown{number}.md") for number in range(2)]
    body = await w.answer(limit="2")
    assert (assets_of(body), body["more"]) == (names(made), False)


# ---- 7: refusals and failures -------------------------------------------------------------------


async def test_the_refusals_of_a_run(w: SearchWorld) -> None:
    """7."""
    without = await w.reads.get(SEARCH + "?query=needle")
    assert without.status_code == 401
    unknown = await w.search(token=w.reads.token("service", "nobody"))
    assert unknown.status_code == 403
    assert not w.requests


def _status(status: int, payload: Any = None) -> httpx.Response:
    return httpx.Response(status, json=payload if payload is not None else {})


def _node_answers(change: str) -> Callable[[SearchWorld], None]:
    def apply(w: SearchWorld) -> None:
        if change == "stale":  # an index name that is no generation of this configuration
            mapping: dict[str, Any] = {w.world.alias: {"mappings": {}}}
            w.documents.inner = httpx.MockTransport(lambda request: _status(200, mapping))
        else:
            w.node.keyword = _status(500 if change == "down" else 400)

    return apply


def _zoekt_answers(status: int, body: bytes) -> Callable[[SearchWorld], None]:
    def apply(w: SearchWorld) -> None:
        w.files.inner = httpx.MockTransport(lambda request: httpx.Response(status, content=body))

    return apply


FAILURES: dict[str, tuple[str, Callable[[SearchWorld], None]]] = {
    "IndexUnavailable": ("IndexUnavailable", _node_answers("down")),
    "IndexRejected": ("IndexRejected", _node_answers("rejected")),
    "IndexStale": ("IndexStale", _node_answers("stale")),
    "CodeIndexRejected": ("CodeIndexRejected", _zoekt_answers(200, b"not json")),
}


@pytest.mark.parametrize(("logged", "fail"), FAILURES.values(), ids=FAILURES.keys())
async def test_every_search_error_is_the_one_503(
    w: SearchWorld,
    logged: str,
    fail: Callable[[SearchWorld], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """7: one engine alone is enough, and only the log says which. A Zoekt that is unavailable is
    no error while documents are found (M08-23, below)."""
    source = await w.source()
    await w.page(source, "page.md")
    await w.repository(source, {"code.py": b"needle\n"})
    assert len((await w.answer())["results"]) == 2
    fail(w)
    caplog.clear()
    response = await w.search()
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert response.headers["Cache-Control"] == "no-store"
    errors = [getattr(r, "fields", {}).get("error") for r in caplog.records]
    assert logged in errors


async def test_a_failing_catalog_read_is_the_same_503(
    w: SearchWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """7."""
    await w.page(await w.source(), "page.md")

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise psycopg.OperationalError("synthetic")

    monkeypatch.setattr(revision_facts, "current", broken)
    response = await w.search()
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)


async def test_a_missing_index_is_an_empty_answer(w: SearchWorld) -> None:
    """7."""
    w.documents.inner = httpx.MockTransport(lambda request: _status(404))
    body = await w.answer()
    assert (body["results"], body["more"]) == ([], False)


# ---- M08-23: the documents come without the code index -------------------------------------------
# The numbers from here to the next line are the criteria of ``docs/work/M08-23.md``.

WITHOUT = {"error": "CodeIndexUnavailable"}


def said(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, Any]]:
    """Each warning of the platform since the last call: its logger, text and fields."""
    found = [
        (r.name, r.getMessage(), r.__dict__.get("fields"))
        for r in caplog.records
        if r.name.startswith("brain") and r.levelno >= logging.WARNING
    ]
    caplog.clear()
    return found


def stop(w: SearchWorld, part: Part, failure: Failure = refused) -> Fails:
    """Zoekt fails in ``part`` from now on; the transport says what it was asked."""
    w.files.inner = fails = Fails(httpx.MockTransport(w._zoekt), part, failure)  # type: ignore[assignment]
    return fails


@pytest.mark.parametrize("part", PARTS)
async def test_the_documents_come_when_zoekt_is_unavailable(
    w: SearchWorld, caplog: pytest.LogCaptureFixture, part: Part
) -> None:
    """1 and 7: a 200 with ``scope_incomplete`` once, also when the scope was narrowed or a source
    is partial, and one line in the log."""
    source, partial = await w.source(), await w.source(complete=False)
    page = await w.page(source, "page.md")
    await w.repository(source, {"code.py": b"needle\n"})
    whole = await w.answer(sources=str(source))
    assert (len(whole["results"]), whole["warnings"]) == (2, [])
    expected = [result for result in whole["results"] if result["asset"] == str(page.asset)]
    said(caplog)
    for name, failure in UNAVAILABLE.items():
        if name == "never":  # below
            continue
        stop(w, part, failure)
        for sources in (str(source), f"{source},{uuid4()}", f"{source},{partial}", None):
            body = await w.answer(sources=sources)
            assert body == whole | {"results": expected, "warnings": ["scope_incomplete"]}, name
            ((_, _, fields),) = said(caplog)
            assert fields == WITHOUT, name


@pytest.mark.parametrize("part", PARTS)
async def test_a_failure_is_never_nothing_found(
    w: SearchWorld, caplog: pytest.LogCaptureFixture, part: Part
) -> None:
    """3: the 503 of any failed run, byte for byte, when no document is left to show."""
    source = await w.source()
    page = await w.page(source, "page.md")
    await w.repository(source, {"code.py": b"needle\n"})
    stop(w, part)
    assert assets_of(await w.answer()) == names([page])

    async def fails() -> None:
        said(caplog)
        response = await w.search()
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert response.headers["Cache-Control"] == "no-store"
        assert said(caplog) == [("brain.api.run_reads", "run read unavailable", WITHOUT)]

    found, w.node.keyword = w.node.keyword, q.found([])
    await fails()  # nothing matches
    w.node.keyword = found
    # A newer revision than the one the document index holds.
    held, w.node.keyword = w.node.keyword, q.found([q.candidate(page.asset, uuid4())])
    await fails()
    w.node.keyword = held
    await w.unlink(page.asset)
    await fails()  # it cannot be cited
    other = await w.page(source, "other.md")
    assert assets_of(await w.answer()) == names([other])
    await w.world.grant(other.asset, (BOB,))
    await fails()  # it is hidden


@pytest.mark.parametrize("part", PARTS)
async def test_a_wrong_answer_of_zoekt_stays_the_503(w: SearchWorld, part: Part) -> None:
    """4."""
    source = await w.source()
    await w.page(source, "page.md")
    await w.repository(source, {"code.py": b"needle\n"})
    for name, failure in REJECTED.items():
        stop(w, part, failure)
        response = await w.search()
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY), name


class Slow(httpx.AsyncBaseTransport):
    """``inner``, whose first answer takes ``seconds`` of the loop's clock."""

    def __init__(self, inner: httpx.AsyncBaseTransport, clock: LoopClock, seconds: float) -> None:
        self.inner, self.clock, self.seconds = inner, clock, seconds

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        seconds, self.seconds = self.seconds, 0.0
        self.clock.pass_seconds(seconds)
        return await self.inner.handle_async_request(request)


# In the loop's clock, which the test moves on: only the statements take real time. The code part
# ends at 15 of the 20 seconds of the bound, so the run has 7 real seconds to ask Zoekt in and
# 5 for the answer. The bound is no longer: Zoekt's own time, 15 seconds from when it is asked,
# must be past the end of a run that counts the code part from too late.
HOLD: Final = 20.0
SLOW: Final = 8.0
CODE_OVER: Final = 15.0


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("slow", ["nothing", "the borrow", "the documents"])
async def test_a_zoekt_that_never_answers_leaves_time_for_the_answer(
    w: SearchWorld, monkeypatch: pytest.MonkeyPatch, part: Part, slow: str
) -> None:
    """5: within the bound. A borrow or a document search of 8 of its 20 seconds leaves the code
    part 7: with 15 of its own the run would end first."""
    source = await w.source()
    page = await w.page(source, "page.md")
    await w.repository(source, {"code.py": b"needle\n"})
    clock = LoopClock(monkeypatch)
    began = 0.0

    @asynccontextmanager
    async def borrowed() -> AsyncIterator[Connection]:
        nonlocal began
        began = clock.time()  # the hold bound has just begun
        if slow == "the borrow":
            clock.pass_seconds(SLOW)
        async with w.factory() as conn:
            yield conn

    async def to_the_end_of_the_code_part(asked: Part) -> httpx.Response:
        clock.pass_to(began + CODE_OVER)
        return await never(asked)

    w.reads.configure(run_timeout=HOLD, connections=borrowed)
    if slow == "the documents":
        w.documents.inner = Slow(httpx.MockTransport(w.node), clock, SLOW)  # type: ignore[assignment]
    fails = stop(w, part, to_the_end_of_the_code_part)
    body = await w.answer()
    assert fails.asked[-1:] == [part], f"Zoekt was asked {fails.asked}, the last not the {part}"
    assert (assets_of(body), body["warnings"]) == (names([page]), ["scope_incomplete"])
    assert w.factory.open == 0
    w.reads.configure(connections=w.factory)
    w.files.inner = httpx.MockTransport(w._zoekt)
    assert len((await w.answer())["results"]) == 2


def slow_selection(w: SearchWorld, clock: LoopClock, seconds: float) -> ConnectionFactory:
    """Connections on which the statement that reads the manifests of the selection takes until
    ``seconds`` after the run borrowed them, in the loop's clock."""

    class Waits(psycopg.AsyncCursor[Any]):
        async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            if "code_index_files" in query_text(query).decode():
                clock.pass_to(started + seconds)
            return await super().execute(query, *args, **kwargs)

    started = 0.0

    @asynccontextmanager
    async def connect() -> AsyncIterator[Connection]:
        nonlocal started
        started = clock.time()
        async with await psycopg.AsyncConnection.connect(
            w.world.connect.url, autocommit=True, cursor_factory=Waits
        ) as conn:
            yield conn

    return connect


async def test_a_selection_that_uses_the_time_up_asks_zoekt_nothing(
    w: SearchWorld, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5, amendment: the caller with a readable repository gets the page and the warning, the one
    without gets what he gets without the delay."""
    mine, other = await w.source(), await w.source()
    page, issue = await w.page(mine, "page.md"), await w.page(other, "issue/1")
    await w.repository(mine, {"code.py": b"needle\n"})
    (hidden,) = (await w.repository(other, {"hidden.py": b"needle\n"})).values()
    await w.world.grant(hidden.asset, (BOB,))
    without = await w.search(sources=str(other))
    assert (assets_of(without.json()), without.json()["warnings"]) == (names([issue]), [])
    fails = stop(w, "list")
    said(caplog)
    clock = LoopClock(monkeypatch)
    # The code part ends at 30 of the 40 seconds, and the selection takes 32.
    w.reads.configure(run_timeout=40.0, connections=slow_selection(w, clock, 32.0))
    again = await w.search(sources=str(other))
    assert raw(again) == raw(without)
    assert said(caplog) == []
    body = await w.answer(sources=str(mine))
    assert (assets_of(body), body["warnings"]) == (names([page]), ["scope_incomplete"])
    assert [fields for _, _, fields in said(caplog)] == [WITHOUT]
    assert fails.asked == []


async def test_an_unavailable_zoekt_says_nothing_of_what_is_hidden(
    w: SearchWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """6: with a document result and without one, the bytes and the log lines are the same
    whether or not a hidden repository exists, for a caller who can read none beside it and for
    one who can."""
    source, second = await w.source(), await w.source()
    await w.page(source, "page.md")
    await w.page(second, "second.md")
    found = w.node.keyword

    async def answers(source: UUID) -> list[Any]:
        """Two for Zoekt running, then two for each part it can fail in: with a document that
        matches and without one."""
        seen: list[Any] = []
        for part in (None, *PARTS):
            w.files.inner = httpx.MockTransport(w._zoekt)
            if part is not None:
                stop(w, part)
            for keyword in (found, q.found([])):
                w.node.keyword = keyword
                said(caplog)
                seen.append((raw(await w.search(sources=str(source))), said(caplog)))
        w.node.keyword = found
        return seen

    def statuses(seen: list[Any]) -> list[int]:
        return [status for (status, _, _), _ in seen]

    async def hide(source: UUID, name: str, *beside: str) -> None:
        """A new repository in which ``name`` is hidden and the files ``beside`` it are not."""
        made = await w.repository(source, dict.fromkeys((name, *beside), b"needle\n"))
        await w.world.grant(made[name].asset, (BOB,))

    empty = await answers(source)
    assert statuses(empty) == [200] * 8
    assert [json.loads(body)["warnings"] for (_, _, body), _ in empty] == [[]] * 8
    assert [logged for _, logged in empty] == [[]] * 8
    assert empty == empty[:2] * 4  # stopped as running: there is nothing to ask for
    await hide(source, "theirs.py")
    assert await answers(source) == empty
    await hide(source, "rest.py", "some.py")
    assert await answers(source) == empty
    # A readable repository beside them that the index job has not seen yet.
    await w.code.repository(source, 9, {b"waiting.py": b"needle\n"})
    assert await answers(source) == empty

    # With a readable repository that is indexed, the failure is told: the same with a hidden one
    # beside it, whether or not that holds the text.
    await w.repository(second, {"mine.py": b"needle\n"})
    alone = await answers(second)
    assert statuses(alone) == [200, 200, *[200, 503] * 3]
    await hide(second, "other.py")
    del w.matches[-1]
    assert await answers(second) == alone
    await hide(second, "same.py")
    assert await answers(second) == alone


async def test_what_zoekt_said_goes_nowhere(
    w: SearchWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """7: nor do the query, a path or a text, at ``DEBUG``."""
    source = await w.source()
    await w.page(source, "page.md")
    await w.repository(source, {f"{MARK}.py": b"needle\n"})
    caplog.set_level(logging.DEBUG)
    for part in PARTS:
        for failure in (refused, UNAVAILABLE["503"], *REJECTED.values()):
            stop(w, part, failure)
            caplog.clear()
            response = await w.search(f"{MARK}-query")
            shown = f"{response.headers!r}{response.text}" + "".join(
                f"{r.getMessage()} {r.__dict__!r}"
                for r in caplog.records
                if "http://test/" not in r.getMessage()  # the test's own client
            )
            assert MARK not in shown


# ---- 10, 11: quiet, and the boundaries ----------------------------------------------------------

API = Path(__file__).resolve().parents[2] / "src" / "brain" / "api"
NEW = ("cited_calc", "search_engines", "search_query_policy", "search_route")
CLIENTS = {"OpenSearchClient", "ZoektClient", "HttpEmbedder"}


@pytest.mark.parametrize("name", NEW)
def test_the_new_modules_do_not_name_the_cache_bound(name: str) -> None:
    """10."""
    text = (API / f"{name}.py").read_text()
    names_used = {
        value
        for node in ast.walk(ast.parse(text))
        for attribute in ("id", "attr", "name", "arg", "value")
        if isinstance(value := getattr(node, attribute, None), str)
    }
    assert "fresh_until" not in text
    assert not any("fresh_until" in value for value in names_used)
    assert len(text.splitlines()) < 300


def _built(source: str) -> set[str]:
    """The client classes named anywhere but in an annotation or an import."""
    tree = ast.parse(source)
    annotations: set[int] = set()
    for node in ast.walk(tree):
        for attribute in ("annotation", "returns"):
            held = getattr(node, attribute, None)
            if isinstance(held, ast.expr):
                annotations.update(map(id, ast.walk(held)))
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id in CLIENTS and id(node) not in annotations
    }


def test_only_the_engines_module_builds_a_client() -> None:
    """11."""
    builders = {path.stem for path in API.glob("*.py") if _built(path.read_text())}
    assert builders == {"search_engines"}
    assert _built("x = OpenSearchClient(settings)\n") == {"OpenSearchClient"}
    assert _built("def f(x: ZoektClient) -> None: ...\n") == set()


async def test_an_engines_own_error_text_goes_nowhere(
    w: SearchWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """10: not in a log record at DEBUG, a header or the refusal; neither does the query or a
    principal."""
    canary = "LEAK-CANARY-M10-3"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"{canary}-engine")

    await w.page(await w.source(), "page.md")
    w.documents.inner = httpx.MockTransport(refuse)
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    response = await w.search(f"{canary}-query")
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    shown = f"{response.headers!r}" + "".join(
        f"{r.getMessage()} {getattr(r, 'fields', '')}"
        for r in caplog.records
        if "http://test/" not in r.getMessage()  # the test's own client
    )
    assert canary not in shown
    assert "user/alice" not in shown
