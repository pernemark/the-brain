"""What the six routes and their tools refuse, and to whom they answer (``docs/work/M13-20.md``
criteria 3 and 4). Real PostgreSQL, synthetic data."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from brain.api.app import create_app
from brain.config import Settings
from brain.mcp.server import create_mcp_app
from brain.operations.app import create_operator_app
from brain.operations.mcp_answer_calc import Refused
from brain.operations.mcp_args_policy import app_call
from brain.operations.operator_access import MCP_NAME
from tests.mcp.support import Told
from tests.operations.console_support import UNKNOWN, ActiveConnections, add
from tests.operations.console_write_support import until
from tests.operations.fact_support import ROUTES, Catalog, ask, written
from tests.operations.mcp_support import identities, serving
from tests.operations.support import (
    FORBIDDEN_BODY,
    OPERATOR,
    UNAUTHORIZED_BODY,
    AConn,
    operator,
)

pytestmark = pytest.mark.anyio

CANARY = "canary-what-was-sent"
MESSAGES = {
    ("not_found", "source"): "There is no such source.",
    ("not_found", "collection"): "There is no such collection.",
    ("not_found", "name"): "There is no such identity.",
    "invalid": "The query is not valid.",
    "busy": "Another long read is running. Try again when it has ended.",
}


def refusal(code: str, field: str | None) -> dict[str, Any]:
    message = MESSAGES.get((code, str(field))) or MESSAGES[code]
    return {"error": {"code": code, "field": field, "message": message}}


@pytest.fixture
async def ids(aconn: AConn) -> dict[str, str]:
    """A source with one collection, and another; and what a query may name."""
    await identities(aconn)
    made = Catalog(aconn)
    source, other = await add(aconn, "wiki"), await add(aconn, "other")
    collection = await made.collection(source, "A")
    await made.item(source, collection)
    return {"id": str(source), "other": str(other), "collection": str(collection)}


# --- criterion 3 ----------------------------------------------------------------------------------

NOT_FOUND: list[tuple[str, str, str]] = [
    *((tool, f"source={UNKNOWN}{more}", "source") for tool, more in (
        ("list_gaps", ""), ("list_collections", ""), ("get_collection", "&collection=A"),
        ("list_stalls", ""),
    )),
    *(("list_gaps", f"source={text}", "source") for text in (
        "", CANARY, "{ID}", "%7B{id}%7D", "urn:uuid:{id}", "{id}%0A", "%20{id}", "{id}%00",
        "wiki",
    )),
    ("list_collections", f"source={CANARY}", "source"),
    ("get_collection", f"source={CANARY}&collection=A", "source"),
    ("list_stalls", f"source={CANARY}", "source"),
    ("get_collection", f"source={{id}}&collection={CANARY}", "collection"),
    ("get_collection", "source={id}&collection=", "collection"),
    ("get_collection", "source={id}&collection=a", "collection"),
    ("get_collection", "source={other}&collection=A", "collection"),
    ("get_operator", f"name={CANARY}", "name"),
    ("get_operator", "name=", "name"),
    ("get_operator", f"name={CANARY}%0A%2F%C3%A9", "name"),
]  # fmt: skip
NUMBERS = ("0", "-1", "%2B1", "1.0", "1e2", "x", "", "%201", "01", "1_0", "%D9%A1", "99999")
INVALID: list[tuple[str, str, str | None]] = [
    ("list_collections", "", "source"),
    ("get_collection", "source={id}", "collection"),
    ("get_collection", "collection=A", "source"),
    ("get_operator", "", "name"),
    *((tool, f"{CANARY}=1", None) for tool in ("list_gaps", "check_database_roles")),
    ("list_stalls", "Source={id}", None),
    ("list_collections", "source={id}&timeout_seconds=5", None),
    ("list_gaps", "source={id}&source={id}", "source"),
    ("list_gaps", "limit=1&only_gaps=true&limit=1", "limit"),
    ("get_operator", f"name={MCP_NAME}&name={CANARY}", "name"),
    *(("list_gaps", f"limit={text}", "limit") for text in (*NUMBERS, "501")),
    *(("list_stalls", f"limit={text}", "limit") for text in ("0", "501")),
    *(("list_collections", f"source={{id}}&limit={text}", "limit") for text in ("0", "1001")),
    *(("list_gaps", f"timeout_seconds={text}", "timeout_seconds") for text in (*NUMBERS, "121")),
    *(("list_gaps", f"only_gaps={text}", "only_gaps") for text in ("", "1", "True", "yes")),
    *(("check_database_roles", f"prefix={text}", "prefix") for text in (
        "", "B", "1a", "a-b", "a" * 32, "brain%0A", "brain%00", "%C3%A5", "a;b",
    )),
    ("list_collections", f"source={{id}}&after={CANARY}%00", "after"),
    ("get_collection", f"source={{id}}&collection={CANARY}%00", "collection"),
    ("get_operator", f"name={CANARY}%00", "name"),
    *(("list_stalls", f"after={text}", "after") for text in ("", CANARY, "{ID}", "{id}.none")),
    *(("list_gaps", f"after={text}", "after") for text in (
        "", CANARY, "{ID}", "{id}.", "{id}.None", "{id}.none.none", "{id}.{ID}", ".{id}", "none",
        "{id}%00", UNKNOWN, f"{UNKNOWN}.none",
    )),
    ("list_gaps", "source={id}&after={other}", "after"),
    ("list_gaps", "source={id}&after={other}.none", "after"),
    *((tool, text, None) for tool in ROUTES for text in (
        CANARY, f"{CANARY}%FF=1", "=", "limit", "&", "limit=1&&limit=2",
    )),
    ("get_operator", "name=%FF", None),
    ("get_operator", f"name={CANARY}%ED%A0%80", None),  # a surrogate, as bytes
]  # fmt: skip


def filled(query: str, ids: dict[str, str]) -> str:
    for name, value in {**ids, "ID": ids["id"].upper()}.items():
        query = query.replace(f"{{{name}}}", value)
    return query


@pytest.mark.parametrize(
    ("status", "code", "cases"), [(404, "not_found", NOT_FOUND), (422, "invalid", INVALID)]
)
async def test_the_refusals_of_the_routes(
    db_url: str, ids: dict[str, str], status: int, code: str, cases: Any
) -> None:
    async with serving(db_url) as server:
        for tool, query, field in cases:
            answer = await ask(server, tool, filled(query, ids))
            assert (answer.status_code, answer.json()) == (status, refusal(code, field)), query
            assert answer.headers["content-type"] == "application/json"
            assert answer.headers["cache-control"] == "no-store"
        assert server.connections.active == 0


async def test_the_refusals_of_the_tools(db_url: str, ids: dict[str, str]) -> None:
    """Of the route, byte for byte, or before it from the schema, with the name of the field."""
    from_the_route: list[tuple[str, dict[str, Any], str, str]] = [
        ("list_gaps", {"source": UNKNOWN}, "not_found", "source"),
        ("list_gaps", {"source": CANARY}, "not_found", "source"),
        ("list_gaps", {"after": CANARY}, "invalid", "after"),
        ("list_gaps", {"source": ids["id"], "after": ids["other"]}, "invalid", "after"),
        ("list_collections", {"source": CANARY}, "not_found", "source"),
        ("list_collections", {"source": ids["id"], "after": "\0"}, "invalid", "after"),
        ("get_collection", {"source": UNKNOWN, "collection": "A"}, "not_found", "source"),
        ("get_collection", {"source": ids["id"], "collection": CANARY}, "not_found", "collection"),
        ("get_operator", {"name": CANARY}, "not_found", "name"),
        ("check_database_roles", {"prefix": CANARY}, "invalid", "prefix"),
        ("list_stalls", {"source": CANARY}, "not_found", "source"),
        ("list_stalls", {"after": CANARY}, "invalid", "after"),
    ]
    from_the_schema: list[tuple[str, dict[str, Any], str]] = [
        *(("list_gaps", {"limit": each}, "invalid limit") for each in (0, 501, True, 1.0, "1")),
        *(("list_gaps", {"only_gaps": each}, "invalid only_gaps") for each in (1, "true", None)),
        *(
            ("list_gaps", {"timeout_seconds": each}, "invalid timeout_seconds")
            for each in (0, 121, True, "9")
        ),
        ("list_collections", {}, "invalid source"),
        ("list_collections", {"source": ids["id"], "limit": 1001}, "invalid limit"),
        ("get_collection", {"source": ids["id"]}, "invalid collection"),
        ("get_operator", {"name": 1}, "invalid name"),
        ("get_operator", {CANARY: "x", "name": "x"}, "invalid"),
        ("list_stalls", {"source": None}, "invalid source"),
    ]
    async with serving(db_url) as server:
        for tool, arguments, code, field in from_the_route:
            told = await server.call(tool, arguments)
            assert told.error, arguments
            assert json.loads(told.text) == refusal(code, field), arguments
            assert told.text == (await ask(server, tool, written(arguments))).text
        asked, borrowed = len(server.asked), server.connections.borrows
        for tool, arguments, text in from_the_schema:
            assert await server.call(tool, arguments) == Told(text, True), arguments
        assert (len(server.asked), server.connections.borrows) == (asked, borrowed)


SURROGATES = [
    ("list_gaps", {"source": "a\ud800b"}, "source"),
    ("list_gaps", {"after": "\udfff"}, "after"),
    ("list_collections", {"source": UNKNOWN, "after": "\ud800"}, "after"),
    ("get_collection", {"source": UNKNOWN, "collection": "\udc00\ud800"}, "collection"),
    ("get_operator", {"name": "\ud83d"}, "name"),
    ("check_database_roles", {"prefix": "a\ud800"}, "prefix"),
    ("list_stalls", {"after": "\ud800"}, "after"),
]


@pytest.mark.parametrize(("tool", "arguments", "field"), SURROGATES)
async def test_text_that_is_no_unicode_reaches_no_route(
    db_url: str, tool: str, arguments: dict[str, Any], field: str
) -> None:
    """The SDK does not parse such a message today. Should it, the arguments are checked."""
    with pytest.raises(Refused) as raised:
        app_call(tool, arguments)
    assert raised.value.detail == f"invalid {field}"
    async with serving(db_url) as server:
        answer = await server.raw_call(tool, arguments)
        assert answer.status_code == 400
        assert answer.json()["error"] == {"code": -32700, "message": "Parse error"}
        assert (server.asked, server.connections.borrows) == ([], 0)


@pytest.mark.parametrize("name", ["a&b=c#d%20e+f\r\n\u00e9 \U0001f600", "%", "&source=x", " "])
async def test_an_argument_is_one_value_whatever_it_holds(
    db_url: str, aconn: AConn, ids: dict[str, str], name: str
) -> None:
    made = Catalog(aconn)
    external_id = f"x{name}"
    found = await made.collection(await add(aconn, "odd"), external_id)
    source = str(await made.one("SELECT id FROM sources WHERE name = 'odd'"))
    async with serving(db_url) as server:
        told = await server.call("get_collection", {"source": source, "collection": external_id})
        shown = json.loads(told.text)
        assert (shown["id"], shown["external_id"]) == (str(found), external_id)
        assert [each.path for each in server.asked] == ["/api/collection"]


# --- criterion 4 ----------------------------------------------------------------------------------

GOOD: dict[str, dict[str, Any]] = {
    "list_gaps": {},
    "list_collections": {"source": "{id}"},
    "get_collection": {"source": "{id}", "collection": "A"},
    "get_operator": {"name": MCP_NAME},
    "check_database_roles": {},
    "list_stalls": {},
}
BAD = (f"{CANARY}=1", f"source={UNKNOWN}", f"name={CANARY}", "limit=0", "timeout_seconds=x")


def good(tool: str, ids: dict[str, str]) -> dict[str, Any]:
    return {key: filled(each, ids) for key, each in GOOD[tool].items()}


class Statements(ActiveConnections):
    """Every statement that was sent, by any read."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.sent: list[str] = []

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        async with super()._connect() as conn:
            yield _Noting(conn, self.sent)


class _Noting:
    def __init__(self, inner: AConn, sent: list[str]) -> None:
        self._inner = inner
        self._sent = sent

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        self._sent.append(query.decode() if isinstance(query, bytes) else str(query))
        return await self._inner.execute(query, params)


async def test_who_is_refused_whatever_the_query_holds(
    db_url: str, aconn: AConn, ids: dict[str, str]
) -> None:
    watched = Statements(db_url)
    async with serving(db_url, connections=watched) as server:

        async def routes(token: str, status: int, body: bytes) -> None:
            for tool in ROUTES:
                for query in (written(good(tool, ids)), *BAD):
                    answer = await ask(server, tool, query, token)
                    assert (answer.status_code, answer.content) == (status, body), (tool, query)

        async def tools(token: str, status: int, body: bytes) -> None:
            for tool in ROUTES:
                own = [("Authorization", f"Bearer {token}")]
                told = await server.raw_call(tool, good(tool, ids), own)
                assert (told.status_code, told.content) == (status, body), tool

        transport = httpx.ASGITransport(server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            for tool, path in ROUTES.items():
                answer = await http.get(f"{path}?{written(good(tool, ids))}")
                assert (answer.status_code, answer.content) == (401, UNAUTHORIZED_BODY)
        console, mcp = server.console.token(), server.token()
        for token in (mcp, CANARY):
            await routes(token, 401, UNAUTHORIZED_BODY)
        for token in (console, CANARY):
            await tools(token, 401, UNAUTHORIZED_BODY)
        await routes(server.console.token(name="nobody"), 403, FORBIDDEN_BODY)  # not listed
        await routes(server.console.token("user"), 403, FORBIDDEN_BODY)
        await tools(server.token("nobody"), 403, FORBIDDEN_BODY)
        assert watched.sent == []

        for name in (OPERATOR, MCP_NAME):
            await operator(aconn, name, enabled=False)
        await routes(console, 403, FORBIDDEN_BODY)
        await tools(mcp, 403, FORBIDDEN_BODY)
        await aconn.execute("DELETE FROM service_identities")
        await routes(console, 403, FORBIDDEN_BODY)
        await tools(mcp, 403, FORBIDDEN_BODY)
        # The snapshot's own three statements and the check of the identity, and nothing else.
        assert len({" ".join(each.split())[:40] for each in watched.sent}) == 4
        assert not [each for each in watched.sent if "FROM sources" in each]
        await identities(aconn)
        for tool in ROUTES:  # the control
            assert (await ask(server, tool, written(good(tool, ids)))).status_code == 200


async def test_busy_is_said_to_nobody_without_the_token(
    db_url: str, aconn: AConn, ids: dict[str, str]
) -> None:
    """And to one whose identity is disabled, who has the token: that a long read runs, no more."""
    async with serving(db_url, operator_timeout_seconds=5) as server:
        async with aconn.transaction():
            await aconn.execute("LOCK TABLE coverage_items IN ACCESS EXCLUSIVE MODE")
            query = "timeout_seconds=60"
            held = asyncio.create_task(ask(server, "list_gaps", query))
            await until(lambda: server.connections.active == 1)
            for token in (CANARY, server.token()):
                answer = await ask(server, "list_gaps", query, token)
                assert (answer.status_code, answer.content) == (401, UNAUTHORIZED_BODY)
            nobody = await ask(server, "list_gaps", query, server.console.token(name="nobody"))
            assert (nobody.status_code, nobody.content) == (403, FORBIDDEN_BODY)
            answer = await ask(server, "list_gaps", query)
            assert (answer.status_code, answer.json()) == (409, refusal("busy", None))
            told = await server.raw_call("list_gaps", {"timeout_seconds": 60}, [])
            assert told.status_code == 401
        assert (await held).status_code == 200


async def test_the_other_listeners_do_not_have_them(ids: dict[str, str]) -> None:
    del ids
    without_console = create_operator_app(Settings())
    api = create_app(Settings(), {})
    reader = create_mcp_app(Settings(), api)
    apps: list[Any] = [without_console, api, reader]
    for app in apps:
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            for path in ROUTES.values():
                assert (await http.get(path)).status_code == 404, path


async def test_the_other_methods_are_refused(db_url: str, ids: dict[str, str]) -> None:
    async with serving(db_url) as server:
        transport = httpx.ASGITransport(server.app)
        own = {"Authorization": f"Bearer {server.console.token()}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            for path in ROUTES.values():
                for method in ("POST", "PUT", "PATCH", "DELETE"):
                    answer = await http.request(method, path, headers=own, content=b"{}")
                    assert answer.status_code == 405, (method, path)
                for more in ("/", f"/{ids['id']}", "/x"):
                    assert (await http.get(path + more, headers=own)).status_code == 404
        assert server.connections.borrows == 0
