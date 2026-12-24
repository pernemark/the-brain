"""Who a tool call runs as and over which sources (M10-7 criteria 3, 4 and 5), over ``create_app``
on real PostgreSQL with scripted engines. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from tests.api.run_support import FORBIDDEN_BODY, UNAUTHORIZED_BODY, new_service
from tests.api.search_support import SearchWorld, search_world
from tests.mcp.support import Headers, Mcp, Told, mcp_over, no_store, told
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

NEEDLE = {"query": "needle"}


@dataclass
class World:
    search: SearchWorld
    mcp: Mcp
    first: UUID
    second: UUID


@pytest.fixture
async def w() -> AsyncIterator[World]:
    """Two sources with a page each, granted to ``alice``. The hold bound is long: 50 searches at
    once wait for the few slots, each at most a quarter of it, also on a busy machine."""
    async with search_world(api_run_timeout_seconds=120) as made:
        first, second = await made.source(), await made.source()
        await made.page(first, "one.md")
        await made.page(second, "two.md")
        reads = made.reads
        async with mcp_over(reads.app, reads.fake, reads.authenticator) as mcp:
            yield World(made, mcp, first, second)


def sources_of(answer: Told) -> set[str]:
    assert not answer.error, answer.text
    return {result["source"] for result in json.loads(answer.text)["results"]}


def scope(*values: object) -> Headers:
    return [("X-Brain-Sources", ",".join(str(value) for value in values))]


# --- 3: identity ----------------------------------------------------------------------------------


async def test_a_refused_token_is_the_401_of_the_whole_request(w: World, mode: str) -> None:
    for token in ("unknown", w.mcp.token("alice", "user")[:-1]):
        bearer = [("Authorization", f"Bearer {token}")]
        response = await w.mcp.raw_call("search", NEEDLE, bearer, mode=mode)
        assert (response.status_code, response.content) == (401, UNAUTHORIZED_BODY)
        assert response.headers["www-authenticate"] == "Bearer"
        assert no_store(response)
    assert w.search.factory.borrowed == 0


async def test_an_unknown_service_is_the_403_of_the_whole_request(w: World, mode: str) -> None:
    response = await w.mcp.raw_call("search", NEEDLE, w.mcp.bearer("ghost", "service"), mode=mode)
    assert (response.status_code, response.content) == (403, FORBIDDEN_BODY)
    assert "www-authenticate" not in response.headers
    assert no_store(response)
    assert not w.search.requests


async def test_a_repeated_header_reaches_the_api_as_it_came(w: World, mode: str) -> None:
    """The scope header twice: the API's own refusal, not one of the two."""
    own = w.mcp.bearer()
    sent = [*own, *scope(w.first), *scope(w.second)]
    assert await w.mcp.call("search", NEEDLE, sent, mode=mode) == Told("invalid_sources", True)
    assert w.mcp.asked[-1].values("x-brain-sources") == [str(w.first), str(w.second)]


async def test_only_four_headers_go_on(w: World, mode: str) -> None:
    passed = [
        ("X-Request-ID", "id-1"),
        ("X-Forwarded-For", "203.0.113.1"),
        ("X-Forwarded-For", "203.0.113.2"),
    ]
    dropped = [
        ("Cookie", "session=x"),
        ("X-Brain-Identity", "eve"),
        ("X-Brain-Service", "indexer"),
        ("Proxy-Authorization", "Bearer x"),
        ("Forwarded", "for=203.0.113.9"),
        ("Last-Event-ID", "x"),
    ]
    own = w.mcp.bearer()
    sent = [*own, *scope(w.first), *passed, *dropped]
    assert sources_of(await w.mcp.call("search", NEEDLE, sent, mode=mode)) == {str(w.first)}
    asked = w.mcp.asked[-1]
    assert sorted((name.decode(), value.decode()) for name, value in asked.headers) == sorted(
        (name.lower(), value) for name, value in [*own, *scope(w.first), *passed]
    )


async def test_two_callers_at_once_get_their_own_answers(w: World) -> None:
    """50 mixed calls in both modes: what one caller may see never reaches the other."""
    alice, eve = w.mcp.bearer(), w.mcp.bearer("eve")
    expected = {
        "alice": await w.mcp.call("search", NEEDLE, alice),
        "eve": await w.mcp.call("search", NEEDLE, eve),
    }
    assert sources_of(expected["alice"]) == {str(w.first), str(w.second)}
    assert sources_of(expected["eve"]) == set()
    order = [("alice", alice), ("eve", eve)] * 25
    answers = await asyncio.gather(
        *(
            w.mcp.call("search", NEEDLE, own, mode="2026-07-28" if n % 3 else "2025-11-25")
            for n, (_, own) in enumerate(order)
        )
    )
    assert answers == [expected[who] for who, _ in order]


# --- 4: nothing in the arguments is identity ------------------------------------------------------


@pytest.mark.parametrize(
    "field", ["user", "token", "authorization", "principal", "headers", "_meta", "service"]
)
async def test_an_identity_in_the_arguments_is_refused(w: World, mode: str, field: str) -> None:
    named = {**NEEDLE, field: f"Bearer {w.mcp.token('alice')}"}
    answer = await w.mcp.call("search", named, w.mcp.bearer("eve"), mode=mode)
    assert answer == Told("invalid_request", True)
    assert w.mcp.asked == []


async def test_an_identity_in_meta_changes_nothing(w: World, mode: str) -> None:
    alice = f"Bearer {w.mcp.token('alice')}"
    meta = {
        "user": "alice",
        "token": alice,
        "authorization": alice,
        "principal": ALICE,
        "headers": {"Authorization": alice, "X-Brain-Sources": str(w.first)},
        "io.modelcontextprotocol/clientInfo": {"name": "alice", "version": "0"},
    }
    eve = w.mcp.bearer("eve")
    plain = await w.mcp.call("search", NEEDLE, eve, mode=mode)
    assert await w.mcp.call("search", NEEDLE, eve, mode=mode, meta=meta) == plain
    assert sources_of(plain) == set()
    assert w.mcp.asked[0].headers == w.mcp.asked[1].headers


# --- 5: sources -----------------------------------------------------------------------------------


async def test_the_table_of_sources(w: World, mode: str) -> None:
    """Every row of decision 4: the header the read API received, and what was found."""
    a, b, own = str(w.first), str(w.second), w.mcp.bearer()
    rows: list[tuple[Headers, list[str] | None, list[str], set[str]]] = [
        ([], None, [], {a, b}),
        ([], [a], [a], {a}),
        ([], [a, b], [f"{a},{b}"], {a, b}),
        ([], [a, a], [f"{a},{a}"], {a}),
        (scope(a), None, [a], {a}),
        (scope(a, b), [b], [b], {b}),
        (scope(f" {a.upper()} ", b), [a], [a], {a}),
    ]
    for header, asked, received, found in rows:
        arguments = NEEDLE | ({} if asked is None else {"sources": asked})
        answer = await w.mcp.call("search", arguments, [*own, *header], mode=mode)
        assert w.mcp.asked[-1].values("x-brain-sources") == received
        assert sources_of(answer) == found


async def test_an_empty_scope_finds_nothing_and_asks_no_engine(w: World, mode: str) -> None:
    """The API reads no header as every source: an empty list must not become that."""
    own = w.mcp.bearer()
    empty: list[str] = []
    for header, arguments in (
        ([], {**NEEDLE, "sources": empty}),
        (scope(w.first), {**NEEDLE, "sources": empty}),
        (scope(), {**NEEDLE, "sources": empty}),
        (scope(" "), {**NEEDLE, "sources": empty}),
        (scope(), NEEDLE),
        (scope(" "), NEEDLE),
    ):
        answer = await w.mcp.call("search", arguments, [*own, *header], mode=mode)
        (received,) = w.mcp.asked[-1].values("x-brain-sources")
        assert received.strip() == ""
        assert sources_of(answer) == set()
    assert not w.search.requests


async def test_a_source_outside_the_header_asks_nothing(w: World, mode: str) -> None:
    own, a, b = w.mcp.bearer(), str(w.first), str(w.second)
    for header, asked in (
        (scope(), [a]),
        (scope(" "), [a]),
        (scope(a), [b]),
        (scope(a), [a, b]),
        (scope(a), [str(uuid4())]),
    ):
        arguments = {**NEEDLE, "sources": asked}
        answer = await w.mcp.call("search", arguments, [*own, *header], mode=mode)
        assert answer == Told("sources_not_in_run", True)
    assert w.mcp.asked == []


async def test_a_source_outside_the_entitlement_is_warned_about(w: World, mode: str) -> None:
    """A run's scope is narrowed by the API, which says so."""
    other = str(uuid4())
    arguments = {**NEEDLE, "sources": [str(w.first), other]}
    for header in ([], scope(w.first, other)):
        sent = [*w.mcp.bearer(), *header]
        answer = await w.mcp.call("search", arguments, sent, mode=mode)
        assert sources_of(answer) == {str(w.first)}
        assert json.loads(answer.text)["warnings"] == ["scope_incomplete"]


async def test_what_is_no_list_of_sources_is_refused(w: World, mode: str) -> None:
    a, own = str(w.first), w.mcp.bearer()
    for header, asked in (
        ([], ["x"]),
        ([], [""]),
        ([], [a, f"{a},{a}"]),
        ([], [a] * 101),
        (scope("x"), [a]),
        (scope(a, ""), []),
        (scope("x"), None),
        (scope(*[a] * 101), [a]),
    ):
        arguments = NEEDLE | ({} if asked is None else {"sources": asked})
        answer = await w.mcp.call("search", arguments, [*own, *header], mode=mode)
        assert answer == Told("invalid_sources", True)
    assert not w.search.requests


async def test_a_service_run_carries_its_warning(w: World, mode: str) -> None:
    async with w.search.world.connect() as conn:
        await new_service(conn, "indexer", [w.first], (ALICE,))
        await conn.commit()
    answer = await w.mcp.call("search", NEEDLE, w.mcp.bearer("indexer", "service"), mode=mode)
    assert sources_of(answer) == {str(w.first)}
    assert json.loads(answer.text)["warnings"] == ["permission_unverified"]


# --- 6: over the API ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["a&limit=1", "a#b", "100% %2F", "a+b c", '"it\'s"', "\U0001f600 é", "a\u2028b"]
)
async def test_text_reaches_the_route_as_sent(w: World, mode: str, text: str) -> None:
    """The document engine is asked for exactly that text."""
    answer = await w.mcp.call("search", {"query": text}, mode=mode)
    assert not answer.error, answer.text
    asked = httpx.QueryParams(w.mcp.asked[-1].query)
    assert asked.multi_items() == [("query", text)]
    sent: Any = [done.request for done in w.search.documents.searches]
    assert json.dumps(text) in json.dumps(sent)


async def test_a_refused_call_asks_nothing(w: World, mode: str) -> None:
    asset = str(uuid4())
    for name, arguments, detail in (
        ("write", {}, "unknown_tool"),
        ("search", {}, "invalid_request"),
        ("search", {"query": 1}, "invalid_request"),
        ("search", {"query": "x", "limit": 1.0}, "invalid_request"),
        ("search", {"query": "x", "limit": True}, "invalid_request"),
        ("read", {"asset": asset, "ref": "x"}, "invalid_request"),
        ("read", {"asset": f"{asset}/../../search"}, "not_found"),
        ("read", {"asset": "%2f"}, "not_found"),
        ("related", {"asset": f"{asset}?limit=1"}, "not_found"),
        ("related", {"asset": asset, "types": "uses"}, "invalid_request"),
    ):
        response = await w.mcp.raw_call(name, arguments, mode=mode)
        assert told(response) == Told(detail, True)
    assert (w.mcp.asked, w.mcp.authenticator.calls) == ([], 0)
