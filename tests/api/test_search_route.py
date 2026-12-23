"""``GET /search`` through ``create_app`` on real PostgreSQL with scripted engines
(``docs/work/M10-3.md``). The numbers in the docstrings are its acceptance criteria. Synthetic data
only.
"""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest

from brain.permissions import revision_facts
from brain.search import code_search, combined_search
from tests.api.read_support import INVALID_REQUEST_BODY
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
from tests.search.support import ALICE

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
    "CodeIndexUnavailable": ("CodeIndexUnavailable", _zoekt_answers(500, b"{}")),
    "CodeIndexRejected": ("CodeIndexRejected", _zoekt_answers(200, b"not json")),
}


@pytest.mark.parametrize(("logged", "fail"), FAILURES.values(), ids=FAILURES.keys())
async def test_every_search_error_is_the_one_503(
    w: SearchWorld,
    logged: str,
    fail: Callable[[SearchWorld], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """7: one engine alone is enough, and only the log says which."""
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
