"""What the six routes and tools never show, and what no record holds (``docs/work/M13-20.md``
criterion 10). Real PostgreSQL, synthetic data."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from brain.core import service_identities as si
from brain.core.secret_refs import Secret
from brain.core.source_secrets import store
from brain.operations.operator_access import MCP_NAME
from tests.operations.console_support import ActiveConnections, add, configure, directories, own
from tests.operations.database_role_support import Conn, execute
from tests.operations.fact_support import HASH, ROUTES, Catalog, ask, written
from tests.operations.mcp_support import identities, serving
from tests.operations.support import AConn, settings
from tests.operations.test_console_leaks import capture
from tests.operations.test_leaks import Capture, canary, held_texts, leaked, response_text

__all__ = ["capture"]
pytestmark = pytest.mark.anyio


@pytest.fixture
def own_url(db_url: str) -> Any:
    """The console's database user has a password that nobody else has."""
    password = canary()
    name = f"facts_{canary()[-8:]}"
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN SUPERUSER PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)
            )
        )
        info = psycopg.conninfo.conninfo_to_dict(db_url)
        host, port, base = info["host"], info["port"], info["dbname"]
        try:
            yield f"postgresql://{name}:{password}@{host}:{port}/{base}", password
        finally:
            drop(admin, name)


def drop(admin: Conn, name: str) -> None:
    execute(admin, "DROP ROLE {}", name)


async def test_nothing_of_an_item_a_setting_or_a_credential(
    db_url: str,
    aconn: AConn,
    tmp_path: Path,
    capture: Capture,
    own_url: tuple[str, str],
) -> None:
    url, password = own_url
    kinds = ("setting", "credential", "principal", "path", "title", "external", "link", "reason")
    hidden = {key: canary() for key in kinds} | {"password": password}
    shown = {key: canary() for key in ("source", "collection", "name")}
    shown["identity"] = "facts-shown"
    asked = {key: canary() for key in ("source", "collection", "name", "after", "key")}
    base = tmp_path / canary()
    hidden["directory"] = base.name
    base.mkdir()
    changes = directories(base)
    await identities(aconn)
    await si.upsert(aconn, shown["identity"], description=hidden["title"], enabled=True)
    await si.set_principals(aconn, shown["identity"], [f"fake:group/{hidden['principal']}"])
    source = await add(aconn, shown["source"])
    canary_key = canary().replace("-", "_").lower()
    await configure(
        aconn, source, {f"{canary_key}_ref": own(source, canary_key), "url": hidden["setting"]}
    )
    store(settings(**changes), source, canary_key, Secret(hidden["credential"]))
    made = Catalog(aconn)
    collection = await made.collection(source, shown["collection"], shown["name"])
    items = [
        await made.item(source, collection, state="failed", reason=f"{hidden['reason']} a text"),
        await made.item(source, collection, outcome="failed"),
        await made.item(source, evidence="error"),
    ]
    stalled = str(await made.stall(items[1]))
    await aconn.execute(
        "UPDATE assets SET path = %s, title = %s, canonical_url = %s, "
        "external_id = external_id || %s",
        (hidden["path"], hidden["title"], f"https://x/{hidden['link']}", hidden["external"]),
    )
    ids = [str(asset) for asset, _ in items] + [
        str(revision) for _, revision in items if str(revision) != stalled
    ]
    never = [*hidden.values(), *ids, HASH, canary_key]
    good: dict[str, dict[str, Any]] = {
        "list_gaps": {},
        "list_collections": {"source": str(source)},
        "get_collection": {"source": str(source), "collection": shown["collection"]},
        "get_operator": {"name": shown["identity"]},
        "check_database_roles": {},
        "list_stalls": {},
    }
    bad: list[tuple[str, dict[str, Any]]] = [
        ("list_gaps", {"source": asked["source"]}),
        ("list_gaps", {"after": asked["after"]}),
        ("list_collections", {"source": str(source), "after": asked["after"]}),
        ("get_collection", {"source": str(source), "collection": asked["collection"]}),
        ("get_operator", {"name": asked["name"]}),
        ("check_database_roles", {"prefix": asked["name"]}),
        ("list_stalls", {"source": asked["source"]}),
        ("list_stalls", {asked["key"]: asked["name"]}),
    ]
    capture.texts.clear()  # the test's own writes
    async with serving(url, **changes) as server:
        tokens = [server.console.token(), server.token()]
        never += tokens
        answers = {tool: await ask(server, tool, written(each)) for tool, each in good.items()}
        told = {tool: await server.call(tool, each) for tool, each in good.items()}
        assert {each.status_code for each in answers.values()} == {200}
        assert not [tool for tool, each in told.items() if each.error]
        refused = [await ask(server, tool, written(each)) for tool, each in bad]
        # The one that stays 200 is the place in the list of external ids: any text is one.
        assert sorted(each.status_code for each in refused) == [200, 404, 404, 404, 404, *[422] * 3]
        texts = [(await server.call(tool, each)).text for tool, each in bad]
        lost = await failing(url, base)
        held = held_texts(server.app)

    texts += [response_text(each) for each in [*answers.values(), *refused, *lost]]
    texts += [each.text for each in told.values()]
    assert leaked(never, texts) == []
    assert leaked(list(asked.values()), texts) == []
    # The controls: the names are there, and the one id that an answer may have.
    names = [shown[key] for key in ("source", "collection", "name")]
    assert leaked(names, texts) == names
    assert [tool for tool, each in told.items() if stalled in each.text] == ["list_stalls"]
    assert '"other"' in told["list_gaps"].text  # what the reason that is no code becomes

    assert any('"route": "/api/gaps"' in text for text in capture.texts)  # the control
    everything = [*never, *shown.values(), *asked.values(), stalled, str(source)]
    assert leaked(everything, capture.texts) == []
    assert leaked(everything, held) == []


class Broken:
    """The database's own error repeats a value."""

    def __init__(self, inner: Any, mark: str) -> None:
        self._inner = inner
        self._mark = mark

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if b"sources" in (query if isinstance(query, bytes) else str(query).encode()):
            await self._inner.execute("SELECT %s::int", (self._mark,))
        return await self._inner.execute(query, params)


async def failing(url: str, base: Path) -> list[Any]:
    """The answers of a server whose statements fail with a text that holds the directory's name."""
    connections = ActiveConnections(url, wrap=lambda conn: Broken(conn, base.name))
    async with serving(url, connections=connections) as broken:
        found = [await ask(broken, tool, "") for tool in ("list_gaps", "list_stalls")]
    assert {each.status_code for each in found} >= {503}
    return found


async def test_the_records_of_a_read(db_url: str, aconn: AConn, capture: Capture) -> None:
    await identities(aconn)
    source = await add(aconn, "synthetic")
    async with serving(db_url) as server:
        await ask(server, "list_collections", f"source={source}")
        direct = [json.loads(text) for text in capture.texts if text.startswith('{"')]
        (record,) = [each for each in direct if each.get("msg") == "request"]
        assert (record["route"], record["status"]) == (ROUTES["list_collections"], 200)
        capture.texts.clear()
        await server.call("get_operator", {"name": MCP_NAME})
    assert not [text for text in capture.texts if str(source) in text or UUID(int=0).hex in text]
    assert logging.getLogger().level == logging.DEBUG
    assert any("get_operator" in text for text in capture.texts)
